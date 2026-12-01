package com.fleetinsight.obd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.fleetinsight.obd.data.ServerProfile
import com.fleetinsight.obd.obd.Pids
import com.fleetinsight.obd.service.ConnState
import java.text.DateFormat
import java.util.Date

/**
 * Home: real-time readings from the dongle, DTCs, sync status and the server's
 * latest oneDAL health score for this vehicle.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun HomeScreen(vm: MainViewModel, onPickDevice: () -> Unit) {
    val live by vm.live.collectAsStateWithLifecycle()
    val settings by vm.settings.collectAsStateWithLifecycle()
    val unsynced by vm.unsynced.collectAsStateWithLifecycle()
    val total by vm.total.collectAsStateWithLifecycle()
    val time = DateFormat.getTimeInstance(DateFormat.MEDIUM)

    // Live tiles in pairs; only PIDs the vehicle actually reported are shown.
    val tiles = Pids.ALL.filter { live.values.containsKey(it.key) }.chunked(2)

    LazyColumn(
        Modifier.fillMaxSize().padding(horizontal = 12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item { Spacer(Modifier.size(4.dp)) }
        item {
            Panel("Vehicle connection") {
                val (color, text) = when (live.conn) {
                    ConnState.CONNECTED -> Palette.Ok to "Connected"
                    ConnState.CONNECTING -> Palette.Blue to "Connecting…"
                    ConnState.RECONNECTING -> Palette.Amber to "Reconnecting…"
                    ConnState.ERROR -> Palette.Critical to "Error"
                    ConnState.DISCONNECTED -> Palette.Soft to "Not connected"
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    StatusDot(color); Spacer(Modifier.width(8.dp))
                    Text(text, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                    if (live.demo) Text("  · demo", color = Palette.Amber)
                }
                live.message?.let { Text(it, color = Palette.Critical, fontSize = 13.sp, modifier = Modifier.padding(top = 4.dp)) }
                Spacer(Modifier.size(6.dp))
                if (live.device.isNotBlank()) KeyValue("Adapter", "${live.device} ${live.adapter}".trim())
                if (live.protocol.isNotBlank()) KeyValue("Protocol", live.protocol)
                KeyValue("VIN", live.vin ?: "–")
                if (live.lastUpdate > 0) KeyValue("Last reading", "${time.format(Date(live.lastUpdate))} · round ${live.rounds}")
                Spacer(Modifier.size(8.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (live.conn == ConnState.DISCONNECTED || live.conn == ConnState.ERROR) {
                        Button(onClick = onPickDevice) { Text("Connect dongle") }
                        OutlinedButton(onClick = { vm.connectDemo() }) { Text("Demo vehicle") }
                    } else {
                        OutlinedButton(onClick = { vm.disconnect() }) { Text("Disconnect") }
                    }
                }
            }
        }
        item {
            Panel("Trouble codes") {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    StatusDot(if (live.milOn == true) Palette.Amber else Palette.Ok); Spacer(Modifier.width(8.dp))
                    Text(
                        when (live.milOn) { true -> "Check-engine lamp ON"; false -> "Check-engine lamp off"; null -> "MIL status unknown" } +
                            (live.dtcCount?.let { " · $it stored" } ?: ""),
                        fontWeight = FontWeight.SemiBold,
                    )
                }
                Spacer(Modifier.size(8.dp))
                val d = live.dtcs
                if (d == null) Text("Not read yet", color = Palette.Soft)
                else if (d.stored.isEmpty() && d.pending.isEmpty() && d.permanent.isEmpty()) Text("No codes", color = Palette.Ok)
                else {
                    if (d.stored.isNotEmpty()) { Text("Stored", color = Palette.Soft, fontSize = 12.sp); FlowRow { d.stored.forEach { CodeChip(it) } } }
                    if (d.pending.isNotEmpty()) { Text("Pending", color = Palette.Soft, fontSize = 12.sp); FlowRow { d.pending.forEach { CodeChip(it, pending = true) } } }
                    if (d.permanent.isNotEmpty()) { Text("Permanent", color = Palette.Soft, fontSize = 12.sp); FlowRow { d.permanent.forEach { CodeChip(it) } } }
                }
                live.freezeFrame?.let { ff ->
                    Spacer(Modifier.size(6.dp))
                    Text("Freeze frame for ${ff.dtc ?: "?"}", color = Palette.Soft, fontSize = 12.sp)
                    Text(ff.values.entries.joinToString(" · ") { (k, v) ->
                        val def = Pids.byKey[k]; "${def?.label ?: k} ${"%.${def?.decimals ?: 1}f".format(v)}${def?.unit ?: ""}"
                    }, fontSize = 12.sp)
                }
            }
        }
        item {
            Panel("Server sync") {
                Text(if (settings.serverProfile == ServerProfile.XEON6) "Intel® Xeon® 6" else "Intel® Core™ Ultra", fontWeight = FontWeight.Bold)
                Text(settings.serverUrl, color = Palette.Soft, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                Spacer(Modifier.size(6.dp))
                KeyValue("Buffered", "$unsynced waiting · $total stored on phone")
                KeyValue("Upload every", "${settings.syncIntervalSec} s")
                val ls = live.lastSync
                KeyValue("Last sync", when {
                    ls == null && settings.lastSyncAt == 0L -> "never"
                    ls == null -> time.format(Date(settings.lastSyncAt))
                    ls.error != null -> "failed: ${ls.error}"
                    else -> "${time.format(Date(ls.at))} · ${ls.sent} sent"
                })
                ls?.score?.let { sc ->
                    Spacer(Modifier.size(6.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        StatusDot(Palette.level(sc.level)); Spacer(Modifier.width(8.dp))
                        Text("Health ${sc.health ?: "–"} · ${sc.level ?: "unknown"}", fontWeight = FontWeight.Bold, color = Palette.level(sc.level))
                    }
                    sc.failureModeLabel?.takeIf { sc.failureMode != "healthy" }?.let { Text("Predicted: $it", fontSize = 13.sp) }
                    sc.rulDays?.let { Text("Remaining useful life ≈ ${"%.0f".format(it)} days", fontSize = 13.sp, color = Palette.Soft) }
                }
                Spacer(Modifier.size(8.dp))
                OutlinedButton(onClick = { vm.syncNow() }) { Text("Sync now") }
            }
        }
        item { Text("LIVE READINGS", color = Palette.Soft, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(start = 4.dp)) }
        if (tiles.isEmpty()) item { Text("Connect the dongle (or start the demo vehicle) to see live data.", color = Palette.Soft, modifier = Modifier.padding(4.dp)) }
        items(tiles) { pair ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                pair.forEach { def ->
                    val v = live.values[def.key] ?: 0.0
                    val alert = when (def.key) {
                        "coolant_c" -> v > 105
                        "ltft_b1_pct", "ltft_b2_pct" -> kotlin.math.abs(v) > 10
                        "module_voltage_v" -> (live.values["rpm"] ?: 0.0) > 500 && v < 13.2
                        else -> false
                    }
                    ValueTile(def.label, "%.${def.decimals}f".format(v), def.unit, alert, Modifier.weight(1f))
                }
                if (pair.size == 1) Spacer(Modifier.weight(1f))
            }
        }
        item { Spacer(Modifier.size(12.dp)) }
    }
}
