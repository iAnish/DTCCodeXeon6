package com.fleetinsight.obd.obd

import android.util.Log

/** Everything read from the vehicle in one polling round. */
data class ObdSnapshot(
    val ts: Long,
    val values: Map<String, Double>,
    val milOn: Boolean?,
    val dtcCount: Int?,
    /** Non-null only on rounds where DTCs were read. */
    val dtcs: DtcSet?,
    /** Non-null only on rounds where a freeze frame was read and one exists. */
    val freezeFrame: FreezeFrame?,
)

data class DtcSet(val stored: List<String>, val pending: List<String>, val permanent: List<String>)
data class FreezeFrame(val dtc: String?, val values: Map<String, Double>)

/**
 * High-level OBD-II session on top of an ELM327 transport:
 * initialise the adapter, detect the protocol, discover supported PIDs, read
 * the VIN, then poll live data, DTCs and freeze frames.
 */
class ObdSession(private val transport: ObdTransport) {

    var protocol: String = "unknown"; private set
    var isCan: Boolean = true; private set
    var vin: String? = null; private set
    var adapterVersion: String = ""; private set
    private var supported: Set<Int> = emptySet()
    private var round = 0L

    /** PIDs we know how to decode that this vehicle reports as supported. */
    val supportedDefs: List<PidDef> get() = Pids.ALL.filter { supported.isEmpty() || it.pid in supported }

    suspend fun initialise() {
        transport.connect()
        adapterVersion = transport.send("ATZ", 5000)  // reset; reply e.g. "ELM327 v1.5"
        for (cmd in listOf(
            "ATE0",   // echo off
            "ATL0",   // no linefeeds
            "ATS0",   // no spaces between bytes
            "ATH0",   // no CAN/K-line headers
            "ATAT1",  // adaptive timing
            "ATSP0",  // automatic protocol search
        )) transport.send(cmd, 2000)

        // The first request triggers the protocol search, which can take up to ~10 s.
        val first = transport.send("0100", 12_000)
        if (ObdParser.isError(first)) {
            throw IllegalStateException("Vehicle not responding (${first.trim()}). Is the ignition on?")
        }
        val dpn = runCatching { transport.send("ATDPN", 2000) }.getOrDefault("")
        isCan = ObdParser.isCanProtocol(dpn)
        protocol = runCatching { transport.send("ATDP", 2000).trim() }.getOrDefault(dpn)

        // Supported-PID bitmaps: 0x00 -> 01..20, 0x20 -> 21..40, 0x40 -> 41..60
        val s = ObdParser.supportedPids(first, 0x00).toMutableSet()
        var base = 0x20
        while (base <= 0x40 && (base in s)) {
            s += ObdParser.supportedPids(transport.send("01%02X".format(base), 3000), base)
            base += 0x20
        }
        supported = s
        vin = runCatching { ObdParser.vin(transport.send("0902", 5000)) }.getOrNull()
        Log.i(TAG, "OBD ready: protocol=$protocol can=$isCan vin=$vin pids=${supportedDefs.size}")
    }

    /**
     * One polling round. Fast PIDs every round, slow PIDs every 5th round,
     * DTCs + freeze frame when [readDtcs] is true.
     */
    suspend fun poll(readDtcs: Boolean): ObdSnapshot {
        round++
        val values = linkedMapOf<String, Double>()
        for (def in supportedDefs) {
            if (def.pid !in Pids.FAST && round % 5 != 1L) continue
            val raw = transport.send("01%02X".format(def.pid), 2000)
            val data = ObdParser.pidData(raw, 0x01, def.pid) ?: continue
            if (data.size < def.bytes) continue
            values[def.key] = def.decode(data)
        }

        var mil: Boolean? = null
        var count: Int? = null
        var dtcs: DtcSet? = null
        var freeze: FreezeFrame? = null
        if (readDtcs || round == 1L) {
            ObdParser.monitorStatus(transport.send("0101", 2000))?.let { (m, c) -> mil = m; count = c }
            val stored = ObdParser.dtcs(transport.send("03", 4000), 0x03, isCan)
            val pending = ObdParser.dtcs(transport.send("07", 4000), 0x07, isCan)
            val permanent = ObdParser.dtcs(transport.send("0A", 4000), 0x0A, isCan) // not all ECUs support Mode 0A
            dtcs = DtcSet(stored, pending, permanent)
            if (stored.isNotEmpty()) freeze = readFreezeFrame()
        }
        return ObdSnapshot(System.currentTimeMillis(), values, mil, count, dtcs, freeze)
    }

    /** Mode 02 frame 0: the snapshot the ECU stored when the first DTC set. */
    private suspend fun readFreezeFrame(): FreezeFrame? {
        val dtc = ObdParser.freezeFrameDtc(transport.send("020200", 2000)) ?: return null
        val values = linkedMapOf<String, Double>()
        for (pid in Pids.FREEZE) {
            val def = Pids.byPid[pid] ?: continue
            val data = ObdParser.pidData(transport.send("02%02X00".format(pid), 2000), 0x02, pid) ?: continue
            if (data.size >= def.bytes) values[def.key] = def.decode(data)
        }
        return FreezeFrame(dtc, values)
    }

    fun close() = transport.close()

    companion object { private const val TAG = "ObdSession" }
}
