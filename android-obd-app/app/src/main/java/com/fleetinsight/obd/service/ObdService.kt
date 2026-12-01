package com.fleetinsight.obd.service

import android.app.Notification
import android.app.PendingIntent
import android.bluetooth.BluetoothManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.lifecycle.LifecycleService
import androidx.lifecycle.lifecycleScope
import com.fleetinsight.obd.FleetInsightApp
import com.fleetinsight.obd.R
import com.fleetinsight.obd.ServiceLocator
import com.fleetinsight.obd.data.AppSettings
import com.fleetinsight.obd.data.db.ReadingEntity
import com.fleetinsight.obd.obd.BluetoothSppTransport
import com.fleetinsight.obd.obd.ObdSession
import com.fleetinsight.obd.obd.ObdTransport
import com.fleetinsight.obd.obd.SimulatedElm327
import com.fleetinsight.obd.sync.AppJson
import com.fleetinsight.obd.sync.DtcJson
import com.fleetinsight.obd.sync.FreezeJson
import com.fleetinsight.obd.sync.SyncWorker
import com.fleetinsight.obd.ui.MainActivity
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.encodeToString
import java.util.UUID

/**
 * Foreground service that owns the ELM327 connection.
 *
 * Loop: poll PIDs every `pollIntervalMs`, read DTCs + freeze frame every
 * `dtcIntervalSec`, store each snapshot with its timestamp in Room, publish it
 * to [LiveHub] for the home screen, and upload buffered rows every
 * `syncIntervalSec`. Reconnects automatically if the dongle drops out.
 */
class ObdService : LifecycleService() {

    private var obdJob: Job? = null
    private var syncJob: Job? = null
    private var settings = AppSettings()
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onCreate() {
        super.onCreate()
        lifecycleScope.launch { ServiceLocator.settings.flow.collectLatest { settings = it } }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        when (intent?.action) {
            ACTION_STOP -> { stopEverything(); return START_NOT_STICKY }
            ACTION_START -> {
                val demo = intent.getBooleanExtra(EXTRA_DEMO, false)
                val address = intent.getStringExtra(EXTRA_ADDRESS).orEmpty()
                val name = intent.getStringExtra(EXTRA_NAME).orEmpty()
                startInForeground()
                start(demo, address, name)
            }
        }
        return START_STICKY
    }

    private fun startInForeground() {
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE else 0
        ServiceCompat.startForeground(this, NOTIF_ID, notification("Connecting…"), type)
        val pm = getSystemService(PowerManager::class.java)
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "FleetInsight:obd").apply { acquire(6 * 60 * 60 * 1000L) }
    }

    private fun start(demo: Boolean, address: String, name: String) {
        obdJob?.cancel()
        obdJob = lifecycleScope.launch(Dispatchers.IO) { runObdLoop(demo, address, name) }
        if (syncJob?.isActive != true) syncJob = lifecycleScope.launch(Dispatchers.IO) { runSyncLoop() }
    }

    private fun transportFor(demo: Boolean, address: String, name: String): ObdTransport =
        if (demo) SimulatedElm327() else {
            val adapter = getSystemService(BluetoothManager::class.java).adapter
                ?: throw IllegalStateException("This phone has no Bluetooth adapter")
            BluetoothSppTransport(adapter, address, name.ifBlank { address })
        }

    private suspend fun runObdLoop(demo: Boolean, address: String, name: String) {
        var attempt = 0
        while (lifecycleScope.isActive) {
            val transport = try { transportFor(demo, address, name) } catch (e: Exception) {
                LiveHub.update { it.copy(conn = ConnState.ERROR, message = e.message) }; return
            }
            val session = ObdSession(transport)
            try {
                LiveHub.update { it.copy(conn = if (attempt == 0) ConnState.CONNECTING else ConnState.RECONNECTING,
                    device = transport.description, demo = demo, message = null) }
                session.initialise()
                attempt = 0
                LiveHub.update { it.copy(conn = ConnState.CONNECTED, adapter = session.adapterVersion,
                    protocol = session.protocol, vin = session.vin) }
                pollUntilError(session, address)
            } catch (e: CancellationException) {
                session.close(); throw e
            } catch (e: Exception) {
                LiveHub.update { it.copy(conn = ConnState.ERROR, message = e.message ?: e.javaClass.simpleName) }
            } finally {
                session.close()
            }
            if (!settings.autoReconnect) break
            attempt++
            delay(minOf(30_000L, 2_000L * attempt)) // back off: 2 s, 4 s, ... max 30 s
        }
        LiveHub.update { it.copy(conn = ConnState.DISCONNECTED) }
    }

    private suspend fun pollUntilError(session: ObdSession, address: String) {
        var lastDtc = 0L
        var lastNotif = 0L
        // No VIN from Mode 09 (older vehicles): use a stable id derived from the dongle address.
        val vin = session.vin ?: ("ELM-" + address.replace(":", "").ifBlank { "DEMO" })
        while (lifecycleScope.isActive) {
            val started = System.currentTimeMillis()
            val readDtcs = started - lastDtc >= settings.dtcIntervalSec * 1000L
            val snap = session.poll(readDtcs)
            if (readDtcs) lastDtc = started
            if (snap.values.isEmpty() && snap.dtcs == null) throw IllegalStateException("No data from vehicle (engine off?)")

            // 1) persist with timestamp – kept until the server confirms receipt
            ServiceLocator.database.readingDao().insert(
                ReadingEntity(
                    id = UUID.randomUUID().toString(),
                    vin = vin,
                    ts = snap.ts,
                    pidsJson = AppJson.encodeToString(snap.values),
                    milOn = snap.milOn,
                    dtcCount = snap.dtcCount,
                    dtcsJson = snap.dtcs?.let { AppJson.encodeToString(DtcJson(it.stored, it.pending, it.permanent)) },
                    freezeJson = snap.freezeFrame?.let { AppJson.encodeToString(FreezeJson(it.dtc, it.values)) },
                    protocol = session.protocol,
                )
            )
            // 2) publish for the live home screen
            LiveHub.update { s ->
                s.copy(values = s.values + snap.values, lastUpdate = snap.ts, rounds = s.rounds + 1, vin = vin,
                    milOn = snap.milOn ?: s.milOn, dtcCount = snap.dtcCount ?: s.dtcCount,
                    dtcs = snap.dtcs ?: s.dtcs, freezeFrame = snap.freezeFrame ?: s.freezeFrame, message = null)
            }
            if (started - lastNotif > 5000) {
                lastNotif = started
                val v = LiveHub.state.value.values
                updateNotification("RPM ${v["rpm"]?.toInt() ?: "–"} · ${v["speed_kmh"]?.toInt() ?: "–"} km/h · " +
                        "coolant ${v["coolant_c"]?.toInt() ?: "–"} °C" +
                        (LiveHub.state.value.dtcs?.stored?.takeIf { it.isNotEmpty() }?.let { " · DTC ${it.joinToString()}" } ?: ""))
            }
            delay((settings.pollIntervalMs - (System.currentTimeMillis() - started)).coerceAtLeast(50))
        }
    }

    private suspend fun runSyncLoop() {
        while (lifecycleScope.isActive) {
            delay(settings.syncIntervalSec * 1000L)
            val r = ServiceLocator.syncClient.sync()
            LiveHub.update { it.copy(lastSync = r) }
        }
    }

    private fun notification(text: String): Notification {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val stop = PendingIntent.getService(this, 1, Intent(this, ObdService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)
        return NotificationCompat.Builder(this, FleetInsightApp.CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_obd)
            .setContentTitle("Fleet Insight – reading vehicle")
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(open)
            .addAction(0, "Disconnect", stop)
            .build()
    }

    private fun updateNotification(text: String) {
        getSystemService(android.app.NotificationManager::class.java).notify(NOTIF_ID, notification(text))
    }

    private fun stopEverything() {
        obdJob?.cancel(); syncJob?.cancel()
        LiveHub.update { it.copy(conn = ConnState.DISCONNECTED) }
        // Final flush of buffered readings. Runs outside the service scope, which ends with the service;
        // anything still unsent is picked up by SyncWorker.
        CoroutineScope(SupervisorJob() + Dispatchers.IO).launch {
            val r = ServiceLocator.syncClient.sync()
            LiveHub.update { it.copy(lastSync = r) }
        }
        SyncWorker.syncNow(applicationContext)
        wakeLock?.takeIf { it.isHeld }?.release()
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        wakeLock?.takeIf { it.isHeld }?.release()
        super.onDestroy()
    }

    companion object {
        const val ACTION_START = "com.fleetinsight.obd.START"
        const val ACTION_STOP = "com.fleetinsight.obd.STOP"
        const val EXTRA_DEMO = "demo"
        const val EXTRA_ADDRESS = "address"
        const val EXTRA_NAME = "name"
        private const val NOTIF_ID = 417

        fun start(ctx: Context, address: String, name: String, demo: Boolean) {
            val i = Intent(ctx, ObdService::class.java).setAction(ACTION_START)
                .putExtra(EXTRA_ADDRESS, address).putExtra(EXTRA_NAME, name).putExtra(EXTRA_DEMO, demo)
            ctx.startForegroundService(i)
        }

        fun stop(ctx: Context) {
            ctx.startService(Intent(ctx, ObdService::class.java).setAction(ACTION_STOP))
        }
    }
}
