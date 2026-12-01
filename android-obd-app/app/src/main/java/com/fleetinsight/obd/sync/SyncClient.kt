package com.fleetinsight.obd.sync

import android.annotation.SuppressLint
import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.provider.Settings
import com.fleetinsight.obd.BuildConfigInfo
import com.fleetinsight.obd.ServiceLocator
import com.fleetinsight.obd.data.SettingsRepository
import com.fleetinsight.obd.data.db.ReadingDao
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.util.concurrent.TimeUnit

data class SyncResult(
    val sent: Int,
    val pending: Int,
    val error: String? = null,
    val score: ServerScore? = null,
    val serverProfile: String? = null,
    val at: Long = System.currentTimeMillis(),
)

/**
 * Uploads buffered readings to the selected server (Intel Xeon 6 or Core Ultra).
 *
 * Readings stay in the local Room database until the server answers 2xx; then
 * they are marked synced and purged after the retention period. Batches go
 * oldest-first, grouped by VIN, at most [BATCH] records per request.
 */
class SyncClient(
    private val dao: ReadingDao,
    private val settings: SettingsRepository,
) {
    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .build()
    private val mutex = Mutex()
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    suspend fun sync(): SyncResult = mutex.withLock {
        withContext(Dispatchers.IO) {
            val s = settings.current()
            if (s.wifiOnly && !isUnmetered(ServiceLocator.appContext)) {
                return@withContext SyncResult(0, -1, "Waiting for Wi-Fi (Wi-Fi-only sync is on)")
            }
            var sent = 0
            var lastScore: ServerScore? = null
            var profile: String? = null
            try {
                for (round in 0 until MAX_BATCHES) {
                    val batch = dao.unsynced(BATCH)
                    if (batch.isEmpty()) break
                    for ((vin, rows) in batch.groupBy { it.vin }) {
                        val payload = IngestPayload(
                            deviceId = deviceId(),
                            appVersion = BuildConfigInfo.VERSION,
                            vehicle = VehicleInfo(
                                vin = vin,
                                name = s.vehicleName.ifBlank { null },
                                vehicleType = s.vehicleType,
                                protocol = rows.lastOrNull { it.protocol != null }?.protocol,
                            ),
                            records = rows.map { r ->
                                RecordOut(
                                    id = r.id, ts = r.ts,
                                    pids = Json.parseToJsonElement(r.pidsJson),
                                    milOn = r.milOn, dtcCount = r.dtcCount,
                                    dtcs = r.dtcsJson?.let { Json.parseToJsonElement(it) },
                                    freezeFrame = r.freezeJson?.let { Json.parseToJsonElement(it) },
                                )
                            },
                        )
                        val resp = post("${s.serverUrl}/api/v1/ingest", AppJson.encodeToString(payload), s.apiKey)
                        dao.markSynced(rows.map { it.id }, System.currentTimeMillis())
                        sent += rows.size
                        resp.score?.let { lastScore = it }
                        profile = resp.profile ?: profile
                    }
                    if (batch.size < BATCH) break
                }
                dao.purgeSynced(System.currentTimeMillis() - s.retentionDays * 86_400_000L)
                settings.setLastSync(System.currentTimeMillis())
                SyncResult(sent, dao.unsynced(1).size, null, lastScore, profile)
            } catch (e: Exception) {
                // Nothing is lost: unsent rows remain unsynced and are retried next time.
                SyncResult(sent, -1, e.message ?: e.javaClass.simpleName, lastScore, profile)
            }
        }
    }

    private fun post(url: String, body: String, apiKey: String): IngestResponse {
        val req = Request.Builder().url(url).post(body.toRequestBody(jsonType)).apply {
            if (apiKey.isNotBlank()) header("X-API-Key", apiKey)
        }.build()
        http.newCall(req).execute().use { r ->
            val text = r.body?.string().orEmpty()
            if (!r.isSuccessful) throw IOException("Server ${r.code}: ${text.take(160)}")
            return AppJson.decodeFromString(IngestResponse.serializer(), text)
        }
    }

    /** GET /api/v1/health on [baseUrl]; returns the server profile on success. */
    suspend fun testConnection(baseUrl: String): Result<String> = withContext(Dispatchers.IO) {
        runCatching {
            val req = Request.Builder().url("${baseUrl.trimEnd('/')}/api/v1/health").get().build()
            http.newCall(req).execute().use { r ->
                val text = r.body?.string().orEmpty()
                if (!r.isSuccessful) throw IOException("HTTP ${r.code}")
                val profile = Regex("\"profile\"\\s*:\\s*\"([^\"]+)\"").find(text)?.groupValues?.get(1) ?: "unknown"
                "OK – server profile: $profile"
            }
        }
    }

    @SuppressLint("HardwareIds")
    private fun deviceId(): String =
        "android-" + (Settings.Secure.getString(ServiceLocator.appContext.contentResolver, Settings.Secure.ANDROID_ID) ?: "unknown")

    private fun isUnmetered(ctx: Context): Boolean {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED)
    }

    companion object {
        const val BATCH = 500
        const val MAX_BATCHES = 20
    }
}
