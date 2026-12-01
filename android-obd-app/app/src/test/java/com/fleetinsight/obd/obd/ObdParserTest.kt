package com.fleetinsight.obd.obd

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Run with: ./gradlew test   (pure JVM, no device needed) */
class ObdParserTest {

    @Test fun rpmFromFirstEcu() {
        val d = ObdParser.pidData("SEARCHING...\r410C1AF8\r410C1AF6", 0x01, 0x0C)!!
        assertArrayEquals(intArrayOf(0x1A, 0xF8), d)
        assertEquals(1726.0, Pids.byPid[0x0C]!!.decode(d), 0.01)
    }

    @Test fun canDtcsSingleAndMultiFrame() {
        assertEquals(listOf("P0171", "P0174"), ObdParser.dtcs("43020171 0174", 0x03, isCan = true))
        assertEquals(listOf("P0171", "P0174", "P0300"),
            ObdParser.dtcs("00A\r0:430301710174\r1:03000000000000", 0x03, isCan = true))
        assertTrue(ObdParser.dtcs("430100\r4300", 0x03, isCan = true).isEmpty())
    }

    @Test fun kLineDtcs() {
        assertEquals(listOf("P0171", "P0174"), ObdParser.dtcs("4301710174000000", 0x03, isCan = false))
        assertTrue(ObdParser.dtcs("NO DATA", 0x03, isCan = true).isEmpty())
    }

    @Test fun dtcLetters() {
        assertEquals("U0100", ObdParser.decodeDtc(0xC1, 0x00))
        assertEquals("C0035", ObdParser.decodeDtc(0x40, 0x35))
        assertEquals("B0001", ObdParser.decodeDtc(0x80, 0x01))
    }

    @Test fun vinCanMultiFrame() {
        assertEquals("2DEMVAN417XFLT001",
            ObdParser.vin("014\r0:4902013244454D56\r1:414E3431375846\r2:4C543030310000"))
    }

    @Test fun supportedPids() {
        val s = ObdParser.supportedPids("41009FBF8003", 0x00)
        assertTrue(0x0C in s && 0x05 in s && 0x20 in s && 0x02 !in s)
    }

    @Test fun freezeFrameDtcAndMil() {
        assertEquals("P0171", ObdParser.freezeFrameDtc("4202000171"))
        assertEquals(Pair(true, 2), ObdParser.monitorStatus("410182 07E500"))
    }

    @Test fun canProtocolDetection() {
        assertTrue(ObdParser.isCanProtocol("A6"))
        assertTrue(!ObdParser.isCanProtocol("3"))
    }
}
