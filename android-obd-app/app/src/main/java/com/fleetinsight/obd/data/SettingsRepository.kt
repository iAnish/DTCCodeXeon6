package com.fleetinsight.obd.data

import android.content.Context
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

private val Context.dataStore by preferencesDataStore(name = "settings")

/** Which Intel server the app uploads to. Both URLs are kept so you can switch on stage. */
enum class ServerProfile(val label: String) {
    XEON6("Intel® Xeon® 6 (data center / cloud)"),
    CORE_ULTRA("Intel® Core™ Ultra (edge / depot)")
}

/** Every user-configurable option, with defaults suited to a live demo. */
data class AppSettings(
    val serverProfile: ServerProfile = ServerProfile.XEON6,
    val xeonUrl: String = "http://192.168.1.50:8080",
    val coreUltraUrl: String = "http://192.168.1.60:8080",
    val apiKey: String = "",
    /** How often buffered readings are uploaded (seconds). */
    val syncIntervalSec: Int = 15,
    /** Delay between PID polling rounds (milliseconds). */
    val pollIntervalMs: Int = 1000,
    /** How often stored/pending/permanent DTCs and the freeze frame are read (seconds). */
    val dtcIntervalSec: Int = 30,
    val wifiOnly: Boolean = false,
    val autoReconnect: Boolean = true,
    /** Synced readings older than this are deleted from the phone. Unsynced ones are never deleted. */
    val retentionDays: Int = 7,
    val vehicleName: String = "",
    val vehicleType: String = "car",
    val lastDeviceAddress: String = "",
    val lastDeviceName: String = "",
    val lastSyncAt: Long = 0L,
) {
    /** URL of the server selected in Settings. */
    val serverUrl: String get() = if (serverProfile == ServerProfile.XEON6) xeonUrl else coreUltraUrl
}

class SettingsRepository(private val context: Context) {

    private object K {
        val PROFILE = stringPreferencesKey("server_profile")
        val XEON_URL = stringPreferencesKey("xeon_url")
        val CORE_URL = stringPreferencesKey("core_ultra_url")
        val API_KEY = stringPreferencesKey("api_key")
        val SYNC_S = intPreferencesKey("sync_interval_s")
        val POLL_MS = intPreferencesKey("poll_interval_ms")
        val DTC_S = intPreferencesKey("dtc_interval_s")
        val WIFI_ONLY = booleanPreferencesKey("wifi_only")
        val AUTO_RECONNECT = booleanPreferencesKey("auto_reconnect")
        val RETENTION = intPreferencesKey("retention_days")
        val VEHICLE_NAME = stringPreferencesKey("vehicle_name")
        val VEHICLE_TYPE = stringPreferencesKey("vehicle_type")
        val DEVICE_ADDR = stringPreferencesKey("device_address")
        val DEVICE_NAME = stringPreferencesKey("device_name")
        val LAST_SYNC = longPreferencesKey("last_sync")
    }

    val flow: Flow<AppSettings> = context.dataStore.data.map { it.toSettings() }

    suspend fun current(): AppSettings = flow.first()

    private fun Preferences.toSettings() = AppSettings().let { d ->
        AppSettings(
            serverProfile = this[K.PROFILE]?.let { runCatching { ServerProfile.valueOf(it) }.getOrNull() } ?: d.serverProfile,
            xeonUrl = this[K.XEON_URL] ?: d.xeonUrl,
            coreUltraUrl = this[K.CORE_URL] ?: d.coreUltraUrl,
            apiKey = this[K.API_KEY] ?: d.apiKey,
            syncIntervalSec = this[K.SYNC_S] ?: d.syncIntervalSec,
            pollIntervalMs = this[K.POLL_MS] ?: d.pollIntervalMs,
            dtcIntervalSec = this[K.DTC_S] ?: d.dtcIntervalSec,
            wifiOnly = this[K.WIFI_ONLY] ?: d.wifiOnly,
            autoReconnect = this[K.AUTO_RECONNECT] ?: d.autoReconnect,
            retentionDays = this[K.RETENTION] ?: d.retentionDays,
            vehicleName = this[K.VEHICLE_NAME] ?: d.vehicleName,
            vehicleType = this[K.VEHICLE_TYPE] ?: d.vehicleType,
            lastDeviceAddress = this[K.DEVICE_ADDR] ?: d.lastDeviceAddress,
            lastDeviceName = this[K.DEVICE_NAME] ?: d.lastDeviceName,
            lastSyncAt = this[K.LAST_SYNC] ?: d.lastSyncAt,
        )
    }

    /** Saves the editable settings (everything shown on the Settings screen). */
    suspend fun save(s: AppSettings) {
        context.dataStore.edit {
            it[K.PROFILE] = s.serverProfile.name
            it[K.XEON_URL] = s.xeonUrl.trim().trimEnd('/')
            it[K.CORE_URL] = s.coreUltraUrl.trim().trimEnd('/')
            it[K.API_KEY] = s.apiKey.trim()
            it[K.SYNC_S] = s.syncIntervalSec.coerceIn(5, 3600)
            it[K.POLL_MS] = s.pollIntervalMs.coerceIn(200, 60_000)
            it[K.DTC_S] = s.dtcIntervalSec.coerceIn(10, 3600)
            it[K.WIFI_ONLY] = s.wifiOnly
            it[K.AUTO_RECONNECT] = s.autoReconnect
            it[K.RETENTION] = s.retentionDays.coerceIn(1, 365)
            it[K.VEHICLE_NAME] = s.vehicleName.trim()
            it[K.VEHICLE_TYPE] = s.vehicleType
        }
    }

    suspend fun setDevice(address: String, name: String) {
        context.dataStore.edit {
            it[K.DEVICE_ADDR] = address
            it[K.DEVICE_NAME] = name
        }
    }

    suspend fun setLastSync(ts: Long) {
        context.dataStore.edit { it[K.LAST_SYNC] = ts }
    }
}
