package com.fleetinsight.obd.obd

import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothSocket
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.UUID

/** A line-oriented link to an ELM327-compatible adapter. */
interface ObdTransport {
    val description: String
    suspend fun connect()
    /** Sends one command and returns everything up to the ELM327 '>' prompt. */
    suspend fun send(command: String, timeoutMs: Long = 4000): String
    fun close()
}

/**
 * Bluetooth Classic SPP (RFCOMM) transport: how almost all ELM327 dongles and
 * clones (and OBDLink LX/MX) talk. Pair the dongle in Android Bluetooth settings
 * first (PIN is usually 1234 or 0000).
 */
class BluetoothSppTransport(
    private val adapter: BluetoothAdapter,
    private val address: String,
    private val name: String,
) : ObdTransport {

    private var socket: BluetoothSocket? = null
    private var input: InputStream? = null
    private var output: OutputStream? = null

    override val description: String get() = "$name ($address)"

    @SuppressLint("MissingPermission") // BLUETOOTH_CONNECT is checked by the UI before the service starts
    override suspend fun connect() = withContext(Dispatchers.IO) {
        val device = adapter.getRemoteDevice(address)
        adapter.cancelDiscovery() // discovery slows RFCOMM connections down
        val s = try {
            device.createRfcommSocketToServiceRecord(SPP_UUID).also { it.connect() }
        } catch (e: IOException) {
            // Some cheap clones only accept the insecure variant.
            device.createInsecureRfcommSocketToServiceRecord(SPP_UUID).also { it.connect() }
        }
        socket = s
        input = s.inputStream
        output = s.outputStream
    }

    override suspend fun send(command: String, timeoutMs: Long): String = withContext(Dispatchers.IO) {
        val out = output ?: throw IOException("not connected")
        val inp = input ?: throw IOException("not connected")
        while (inp.available() > 0) inp.read() // drop stale bytes from a previous timeout
        out.write("$command\r".toByteArray(Charsets.US_ASCII))
        out.flush()
        withTimeout(timeoutMs) {
            val sb = StringBuilder()
            while (true) {
                if (inp.available() > 0) {
                    val c = inp.read()
                    if (c < 0) throw IOException("stream closed")
                    if (c.toChar() == '>') break
                    sb.append(c.toChar())
                } else {
                    kotlinx.coroutines.delay(5)
                }
            }
            sb.toString().replace(command, "").trim() // remove echo if ATE0 has not taken effect yet
        }
    }

    override fun close() {
        runCatching { input?.close() }
        runCatching { output?.close() }
        runCatching { socket?.close() }
        socket = null
    }

    companion object {
        /** Standard Serial Port Profile UUID. */
        val SPP_UUID: UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB")
    }
}
