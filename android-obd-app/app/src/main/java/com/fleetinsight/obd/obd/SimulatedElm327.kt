package com.fleetinsight.obd.obd

import kotlinx.coroutines.delay
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.random.Random

/**
 * A software ELM327 for rehearsals and stage demos without a car.
 *
 * It answers the same AT commands and Mode 01/02/03/07/09/0A requests as a real
 * CAN vehicle (protocol 6), so the whole pipeline (parser, buffer, sync, server,
 * dashboard) is exercised. The simulated van develops the talk's walkthrough
 * fault: a vacuum leak that drives long-term fuel trims lean at idle, then sets
 * P0171/P0174 and turns on the MIL.
 */
class SimulatedElm327(
    /** Seconds for the fault to develop fully. */
    private val rampSeconds: Int = 300,
) : ObdTransport {

    override val description = "Demo vehicle (simulated ELM327)"
    private val start = System.currentTimeMillis()
    private val rnd = Random(417)
    private var coolant = 35.0

    private val vin = "2DEMVAN417XFLT001"

    override suspend fun connect() { delay(600) }
    override fun close() {}

    private fun t() = (System.currentTimeMillis() - start) / 1000.0
    private fun severity() = min(1.0, t() / rampSeconds)

    private fun hex(vararg b: Int) = b.joinToString("") { "%02X".format(it and 0xFF) }

    override suspend fun send(command: String, timeoutMs: Long): String {
        delay(25) // a real adapter takes 20–80 ms per request
        val c = command.uppercase().replace(" ", "")
        return when {
            c == "ATZ" -> "ELM327 v1.5"
            c == "ATI" -> "ELM327 v1.5"
            c == "ATDPN" -> "A6"
            c == "ATDP" -> "AUTO, ISO 15765-4 (CAN 11/500)"
            c == "ATRV" -> "%.1fV".format(13.9 + rnd.nextDouble(-0.1, 0.1))
            c.startsWith("AT") -> "OK"
            c == "0100" -> "4100" + "9FBF8003"   // supports 01, 04-09, 0B-11, 1F, 20
            c == "0120" -> "4120" + "8002A001"   // supports 21, 2F, 31, 33, 40
            c == "0140" -> "4140" + "44000010"   // supports 42, 46, 5C
            c == "0101" -> {
                val stored = storedCodes().size
                "4101" + hex((if (stored > 0) 0x80 else 0) or stored, 0x07, 0xE5, 0x00)
            }
            c.startsWith("01") && c.length == 4 -> mode01(c.substring(2).toInt(16))
            c == "03" -> dtcReply(0x43, storedCodes())
            c == "07" -> dtcReply(0x47, pendingCodes())
            c == "0A" -> dtcReply(0x4A, if (severity() > 0.85) storedCodes().take(1) else emptyList())
            c == "020200" -> if (storedCodes().isEmpty()) "NO DATA" else "420200" + "0171"
            c.startsWith("02") && c.length == 6 -> {
                if (storedCodes().isEmpty()) "NO DATA" else {
                    val r = mode01(c.substring(2, 4).toInt(16))
                    if (r.startsWith("41")) "42" + r.substring(2, 4) + "00" + r.substring(4) else r
                }
            }
            c == "0902" -> "014\r0:4902013244454D56\r1:414E3431375846\r2:4C543030310000"
            else -> "NO DATA"
        }
    }

    private fun storedCodes() = if (severity() > 0.6) listOf(0x0171, 0x0174) else emptyList()
    private fun pendingCodes() = if (severity() in 0.4..0.6) listOf(0x0171) else emptyList()

    private fun dtcReply(prefix: Int, codes: List<Int>): String =
        hex(prefix, codes.size) + codes.joinToString("") { "%04X".format(it) }

    /** Generates one Mode 01 answer for the simulated drive cycle. */
    private fun mode01(pid: Int): String {
        val cycle = (t() % 300)
        val idle = cycle < 90
        val speed = if (idle) 0.0 else max(0.0, 45 + 25 * sin(cycle / 25) + rnd.nextDouble(-3.0, 3.0))
        val rpm = if (idle) 760 + rnd.nextDouble(-15.0, 15.0) else 1400 + speed * 22 + rnd.nextDouble(-50.0, 50.0)
        val load = min(95.0, 20 + speed * 0.5 + rnd.nextDouble(-3.0, 3.0))
        coolant += ((91 + (load - 30) * 0.05) - coolant) * 0.03
        val leak = 22 * severity() * (if (idle) 1.0 else 0.3)
        val ltft = 1.0 + leak + rnd.nextDouble(-1.0, 1.0)
        val stft = rnd.nextDouble(-2.0, 2.0)
        val maf = (if (idle) 3.4 - 0.8 * severity() else 3.4 + rpm * load / 9000) + rnd.nextDouble(-0.1, 0.1)
        val trimByte = { pct: Double -> ((pct * 128 / 100) + 128).toInt().coerceIn(0, 255) }
        val p = "41%02X".format(pid)
        return when (pid) {
            0x04 -> p + hex((load * 255 / 100).toInt())
            0x05 -> p + hex((coolant + 40).toInt())
            0x06, 0x08 -> p + hex(trimByte(stft))
            0x07 -> p + hex(trimByte(ltft))
            0x09 -> p + hex(trimByte(ltft * 0.95))
            0x0B -> p + hex((30 + load * 0.7).toInt())
            0x0C -> (rpm * 4).toInt().let { p + hex(it shr 8, it) }
            0x0D -> p + hex(speed.toInt())
            0x0E -> p + hex(((12 + rnd.nextDouble(-2.0, 2.0) + 64) * 2).toInt())
            0x0F -> p + hex(68)
            0x10 -> (maf * 100).toInt().let { p + hex(it shr 8, it) }
            0x11 -> p + hex(((12 + load * 0.5) * 255 / 100).toInt())
            0x1F -> t().toInt().let { p + hex(it shr 8, it) }
            0x21 -> p + hex(0, if (storedCodes().isEmpty()) 0 else 3)
            0x2F -> p + hex(170)
            0x31 -> p + hex(0x04, 0xD2)
            0x33 -> p + hex(100)
            0x42 -> (14150 + rnd.nextInt(-60, 60)).let { p + hex(it shr 8, it) }
            0x46 -> p + hex(67)
            0x5C -> p + hex((coolant + 40 + 4).toInt())
            else -> "NO DATA"
        }
    }
}
