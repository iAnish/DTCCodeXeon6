package com.fleetinsight.obd.sync

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement

/**
 * JSON contract with the server's POST /api/v1/ingest
 * (see xeon6-server/api/app/main.py: IngestIn / RecordIn).
 */
@Serializable
data class IngestPayload(
    @SerialName("device_id") val deviceId: String,
    @SerialName("app_version") val appVersion: String,
    val vehicle: VehicleInfo,
    val records: List<RecordOut>,
)

@Serializable
data class VehicleInfo(
    val vin: String,
    val name: String? = null,
    @SerialName("vehicle_type") val vehicleType: String? = null,
    val protocol: String? = null,
)

@Serializable
data class RecordOut(
    val id: String,
    val ts: Long,
    val pids: JsonElement,
    @SerialName("mil_on") val milOn: Boolean? = null,
    @SerialName("dtc_count") val dtcCount: Int? = null,
    val dtcs: JsonElement? = null,
    @SerialName("freeze_frame") val freezeFrame: JsonElement? = null,
)

/** The part of the ingest response the app shows on the home screen. */
@Serializable
data class IngestResponse(
    val accepted: Int = 0,
    val duplicates: Int = 0,
    val vin: String? = null,
    val profile: String? = null,
    val score: ServerScore? = null,
)

@Serializable
data class ServerScore(
    val risk: Double? = null,
    val health: Int? = null,
    val level: String? = null,
    @SerialName("failure_mode") val failureMode: String? = null,
    @SerialName("failure_mode_label") val failureModeLabel: String? = null,
    @SerialName("rul_days") val rulDays: Double? = null,
)

@Serializable
data class DtcJson(val stored: List<String>, val pending: List<String>, val permanent: List<String>)

@Serializable
data class FreezeJson(val dtc: String?, val pids: Map<String, Double>)

val AppJson = Json {
    ignoreUnknownKeys = true
    explicitNulls = false
    encodeDefaults = true
}
