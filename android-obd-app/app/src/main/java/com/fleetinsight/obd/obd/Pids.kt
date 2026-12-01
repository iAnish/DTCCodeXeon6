package com.fleetinsight.obd.obd

/**
 * SAE J1979 Mode 01 PIDs read by the app.
 *
 * `key` is the canonical name the server stores (see xeon6-server/api/app/db.py
 * PID_COLUMNS); `decode` turns the data bytes A, B, ... into engineering units.
 */
data class PidDef(
    val pid: Int,
    val key: String,
    val label: String,
    val unit: String,
    val bytes: Int,
    val decimals: Int,
    val decode: (IntArray) -> Double,
)

object Pids {
    private fun a(d: IntArray) = d[0].toDouble()
    private fun ab(d: IntArray) = (d[0] * 256 + d[1]).toDouble()
    private fun trim(d: IntArray) = (d[0] - 128) * 100.0 / 128.0

    val ALL: List<PidDef> = listOf(
        PidDef(0x0C, "rpm", "Engine RPM", "rpm", 2, 0) { ab(it) / 4.0 },
        PidDef(0x0D, "speed_kmh", "Speed", "km/h", 1, 0) { a(it) },
        PidDef(0x05, "coolant_c", "Coolant temp", "°C", 1, 0) { a(it) - 40 },
        PidDef(0x04, "engine_load_pct", "Engine load", "%", 1, 0) { a(it) * 100 / 255 },
        PidDef(0x11, "throttle_pct", "Throttle", "%", 1, 0) { a(it) * 100 / 255 },
        PidDef(0x10, "maf_gps", "MAF airflow", "g/s", 2, 2) { ab(it) / 100.0 },
        PidDef(0x0B, "map_kpa", "Intake MAP", "kPa", 1, 0) { a(it) },
        PidDef(0x0F, "intake_air_c", "Intake air temp", "°C", 1, 0) { a(it) - 40 },
        PidDef(0x06, "stft_b1_pct", "STFT bank 1", "%", 1, 1) { trim(it) },
        PidDef(0x07, "ltft_b1_pct", "LTFT bank 1", "%", 1, 1) { trim(it) },
        PidDef(0x08, "stft_b2_pct", "STFT bank 2", "%", 1, 1) { trim(it) },
        PidDef(0x09, "ltft_b2_pct", "LTFT bank 2", "%", 1, 1) { trim(it) },
        PidDef(0x0E, "timing_adv_deg", "Timing advance", "°", 1, 1) { a(it) / 2 - 64 },
        PidDef(0x42, "module_voltage_v", "Module voltage", "V", 2, 2) { ab(it) / 1000.0 },
        PidDef(0x2F, "fuel_level_pct", "Fuel level", "%", 1, 0) { a(it) * 100 / 255 },
        PidDef(0x5C, "oil_temp_c", "Oil temp", "°C", 1, 0) { a(it) - 40 },
        PidDef(0x46, "ambient_c", "Ambient temp", "°C", 1, 0) { a(it) - 40 },
        PidDef(0x33, "baro_kpa", "Barometric", "kPa", 1, 0) { a(it) },
        PidDef(0x1F, "runtime_s", "Run time", "s", 2, 0) { ab(it) },
        PidDef(0x21, "dist_mil_km", "Distance with MIL", "km", 2, 0) { ab(it) },
        PidDef(0x31, "dist_since_clear_km", "Since codes cleared", "km", 2, 0) { ab(it) },
    )

    /** Fast-changing PIDs polled every round; the rest are polled every few rounds. */
    val FAST = setOf(0x0C, 0x0D, 0x04, 0x11, 0x10, 0x0B, 0x06, 0x08)

    val byKey: Map<String, PidDef> = ALL.associateBy { it.key }
    val byPid: Map<Int, PidDef> = ALL.associateBy { it.pid }

    /** Freeze-frame PIDs requested with Mode 02 (frame 0). */
    val FREEZE = listOf(0x0C, 0x0D, 0x05, 0x04, 0x06, 0x07, 0x10, 0x0B)
}
