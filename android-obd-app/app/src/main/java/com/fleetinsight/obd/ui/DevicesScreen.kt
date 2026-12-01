package com.fleetinsight.obd.ui

import android.content.Intent
import android.provider.Settings
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle

/**
 * Pick the ELM327 dongle. Only paired (bonded) devices are listed: pair the
 * dongle once in Android Bluetooth settings (PIN 1234 or 0000), then tap it here.
 */
@Composable
fun DevicesScreen(vm: MainViewModel, onConnected: () -> Unit) {
    val ctx = LocalContext.current
    val devices by vm.devices.collectAsStateWithLifecycle()
    val settings by vm.settings.collectAsStateWithLifecycle()
    val allowed = hasBluetoothPermission(ctx)
    LaunchedEffect(allowed) { if (allowed) vm.refreshDevices() }

    LazyColumn(Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            Panel("OBD-II dongle") {
                Text("1. Plug the ELM327 dongle into the OBD-II port (under the dashboard) and switch the ignition on.\n" +
                     "2. Pair it in Android Bluetooth settings (PIN 1234 or 0000).\n3. Tap it below.", fontSize = 14.sp)
                Spacer(Modifier.size(8.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { ctx.startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS)) }) { Text("Bluetooth settings") }
                    OutlinedButton(onClick = { if (allowed) vm.refreshDevices() else (ctx as? MainActivity)?.requestRuntimePermissions() }) {
                        Text(if (allowed) "Refresh" else "Grant permission")
                    }
                }
            }
        }
        item {
            DeviceRow("Demo vehicle (simulated ELM327)", "No car needed: develops a P0171/P0174 lean fault", highlight = true) {
                vm.connectDemo(); onConnected()
            }
        }
        if (allowed && devices.isEmpty()) item { Text("No paired devices found.", color = Palette.Soft) }
        items(devices) { d ->
            DeviceRow(d.name, d.address + if (d.address == settings.lastDeviceAddress) " · last used" else "", d.looksLikeObd) {
                vm.connect(d); onConnected()
            }
        }
    }
}

@Composable
private fun DeviceRow(title: String, subtitle: String, highlight: Boolean, onClick: () -> Unit) {
    Panel(if (highlight) "Suggested" else "Paired device", Modifier.clickable(onClick = onClick)) {
        Text(title, fontWeight = FontWeight.Bold, fontSize = 16.sp)
        Text(subtitle, color = Palette.Soft, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
        Spacer(Modifier.size(6.dp))
        Column(Modifier.fillMaxWidth()) { Button(onClick = onClick) { Text("Connect") } }
    }
}
