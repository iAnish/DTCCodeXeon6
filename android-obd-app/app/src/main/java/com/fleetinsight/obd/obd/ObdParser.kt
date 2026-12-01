package com.fleetinsight.obd.obd

/**
 * Pure parsing helpers for ELM327 responses, configured with ATE0 (no echo),
 * ATS0 (no spaces) and ATH0 (no headers).
 *
 * Kept free of Android classes so it can be unit-tested on the JVM.
 */
object ObdParser {

    /**
     * True when the adapter answered with an error ("NO DATA", "?", "CAN ERROR",
     * "UNABLE TO CONNECT", ...) instead of hex data.
     */
    fun isError(raw: String): Boolean = lines(raw).isEmpty()

    /**
     * Splits a raw response into clean hex lines: removes "SEARCHING...",
     * ISO-TP line numbers ("0:", "1:"), the CAN byte-count line ("014") and spaces.
     */
    fun lines(raw: String): List<String> = raw
        .replace("SEARCHING...", "", ignoreCase = true)
        .split('\r', '\n')
        .map { it.trim().replace(" ", "").uppercase() }
        .map { it.replace(Regex("^[0-9A-F]:"), "") }
        .filter { it.isNotEmpty() && it.matches(Regex("^[0-9A-F]+$")) }
        .filterNot { it.length <= 3 } // ISO-TP total-length line, e.g. "014"

    fun hexToBytes(hex: String): IntArray =
        IntArray(hex.length / 2) { hex.substring(it * 2, it * 2 + 2).toInt(16) }

    /**
     * Data bytes of a single-frame Mode 01/02 answer.
     * Mode 01 reply "410C1AF8" -> [0x1A, 0xF8]. Mode 02 reply "420C001AF8" (frame 00) -> [0x1A, 0xF8].
     * With several ECUs answering, the first matching line wins.
     */
    fun pidData(raw: String, mode: Int, pid: Int): IntArray? {
        val prefix = "%02X%02X".format(mode + 0x40, pid)
        val line = lines(raw).firstOrNull { it.startsWith(prefix) } ?: return null
        var payload = line.substring(prefix.length)
        if (mode == 0x02 && payload.length >= 2) payload = payload.substring(2) // skip frame number
        return if (payload.length >= 2) hexToBytes(payload) else null
    }

    /**
     * Supported-PID bitmap (PIDs 0x00, 0x20, 0x40): returns the PIDs flagged as supported.
     * Bit 7 of byte A means PID base+1, ... bit 0 of byte D means PID base+32.
     */
    fun supportedPids(raw: String, base: Int): Set<Int> {
        val d = pidData(raw, 0x01, base) ?: return emptySet()
        val out = mutableSetOf<Int>()
        for (i in 0 until minOf(4, d.size) * 8) {
            if ((d[i / 8] shr (7 - i % 8)) and 1 == 1) out += base + i + 1
        }
        return out
    }

    /** Mode 01 PID 01: MIL (check-engine lamp) state and number of stored DTCs. */
    fun monitorStatus(raw: String): Pair<Boolean, Int>? {
        val d = pidData(raw, 0x01, 0x01) ?: return null
        return Pair(d[0] and 0x80 != 0, d[0] and 0x7F)
    }

    /** Two DTC bytes -> "P0171". Returns null for the 0000 padding. */
    fun decodeDtc(b1: Int, b2: Int): String? {
        if (b1 == 0 && b2 == 0) return null
        val letter = "PCBU"[(b1 shr 6) and 0x03]
        val d1 = (b1 shr 4) and 0x03
        val d2 = b1 and 0x0F
        return "%c%d%X%02X".format(letter, d1, d2, b2)
    }

    /**
     * Mode 03 (stored), 07 (pending) or 0A (permanent) answer -> list of codes.
     * CAN: one message "43 nn b1 b2 ..." where nn is the DTC count (possibly split
     * over ISO-TP frames). Older K-line / J1850 protocols: one or more 7-byte frames
     * "43 b1 b2 b3 b4 b5 b6", without a count byte.
     */
    fun dtcs(raw: String, mode: Int, isCan: Boolean): List<String> {
        val prefix = "%02X".format(mode + 0x40)
        val ls = lines(raw)
        if (ls.isEmpty()) return emptyList()
        val codes = mutableListOf<String>()
        if (isCan) {
            // Each ECU answers with its own message starting with the response prefix;
            // continuation frames (already stripped of "n:") follow without a prefix.
            val messages = mutableListOf<StringBuilder>()
            for (l in ls) {
                if (l.startsWith(prefix)) messages += StringBuilder(l.substring(2)) else messages.lastOrNull()?.append(l)
            }
            for (m in messages) {
                val bytes = hexToBytes(m.toString())
                if (bytes.isEmpty()) continue
                val count = bytes[0]
                var i = 1
                while (i + 1 < bytes.size && codes.size < 64 && (i - 1) / 2 < count) {
                    decodeDtc(bytes[i], bytes[i + 1])?.let { codes += it }
                    i += 2
                }
            }
        } else {
            for (l in ls.filter { it.startsWith(prefix) }) {
                val bytes = hexToBytes(l.substring(2))
                var i = 0
                while (i + 1 < bytes.size) {
                    decodeDtc(bytes[i], bytes[i + 1])?.let { codes += it }
                    i += 2
                }
            }
        }
        return codes.distinct()
    }

    /** Mode 02 PID 02: the DTC that caused the freeze frame to be stored. */
    fun freezeFrameDtc(raw: String): String? {
        val d = pidData(raw, 0x02, 0x02) ?: return null
        return if (d.size >= 2) decodeDtc(d[0], d[1]) else null
    }

    /** Mode 09 PID 02: 17-character VIN (CAN multi-frame or K-line frames). */
    fun vin(raw: String): String? {
        val sb = StringBuilder()
        for (l in lines(raw)) {
            sb.append(if (l.startsWith("4902")) l.substring(6) else l) // drop 49 02 + count/sequence byte
        }
        val text = hexToBytes(sb.toString().let { if (it.length % 2 == 1) it.dropLast(1) else it })
            .map { it.toChar() }
            .filter { it in 'A'..'Z' || it in '0'..'9' }
            .joinToString("")
            .filterNot { it == 'I' || it == 'O' || it == 'Q' }
        return if (text.length >= 17) text.takeLast(17) else null
    }

    /** ATDPN answer, e.g. "A6" (auto, protocol 6) -> 6..9 and A..C are CAN protocols. */
    fun isCanProtocol(dpn: String): Boolean {
        val p = dpn.trim().uppercase().removePrefix("A").take(1)
        return p in listOf("6", "7", "8", "9", "A", "B", "C")
    }
}
