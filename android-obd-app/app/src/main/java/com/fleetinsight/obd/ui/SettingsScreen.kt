package com.fleetinsight.obd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.fleetinsight.obd.data.AppSettings
import com.fleetinsight.obd.data.ServerProfile

/**
 * Settings: which Intel server to use (Xeon 6 or Core Ultra), its URL and API key,
 * how often to upload, how fast to poll, and vehicle details.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SettingsScreen(vm: MainViewModel) {
    val saved by vm.settings.collectAsStateWithLifecycle()
    var s by remember(saved) { mutableStateOf(saved) }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Panel("Server") {
            ServerProfile.entries.forEach { p ->
                Row(
                    Modifier.fillMaxWidth().selectable(selected = s.serverProfile == p, onClick = { s = s.copy(serverProfile = p) }),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RadioButton(selected = s.serverProfile == p, onClick = { s = s.copy(serverProfile = p) })
                    Text(p.label)
                }
            }
            Spacer(Modifier.size(6.dp))
            UrlField("Intel Xeon 6 server URL", s.xeonUrl, { s = s.copy(xeonUrl = it) }) { vm.testServer(s.xeonUrl) }
            UrlField("Intel Core Ultra server URL", s.coreUltraUrl, { s = s.copy(coreUltraUrl = it) }) { vm.testServer(s.coreUltraUrl) }
            OutlinedTextField(
                value = s.apiKey, onValueChange = { s = s.copy(apiKey = it) },
                label = { Text("API key (INGEST_API_KEY on the server)") },
                singleLine = true, visualTransformation = PasswordVisualTransformation(),
                modifier = Modifier.fillMaxWidth(),
            )
        }

        Panel("Upload frequency") {
            Text("Buffered readings are uploaded every:", fontSize = 14.sp)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf(5 to "5 s", 15 to "15 s", 30 to "30 s", 60 to "1 min", 300 to "5 min", 900 to "15 min").forEach { (v, l) ->
                    FilterChip(selected = s.syncIntervalSec == v, onClick = { s = s.copy(syncIntervalSec = v) }, label = { Text(l) })
                }
            }
            NumberField("Custom interval (seconds, 5–3600)", s.syncIntervalSec) { s = s.copy(syncIntervalSec = it) }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Switch(checked = s.wifiOnly, onCheckedChange = { s = s.copy(wifiOnly = it) })
                Text("  Upload on Wi-Fi only")
            }
            NumberField("Keep synced readings on phone (days)", s.retentionDays) { s = s.copy(retentionDays = it) }
            Text("Unsynced readings are never deleted.", color = Palette.Soft, fontSize = 12.sp)
        }

        Panel("Reading the vehicle") {
            NumberField("PID polling interval (ms, 200–60000)", s.pollIntervalMs) { s = s.copy(pollIntervalMs = it) }
            NumberField("DTC + freeze-frame read interval (s)", s.dtcIntervalSec) { s = s.copy(dtcIntervalSec = it) }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Switch(checked = s.autoReconnect, onCheckedChange = { s = s.copy(autoReconnect = it) })
                Text("  Reconnect automatically")
            }
        }

        Panel("Vehicle") {
            OutlinedTextField(
                value = s.vehicleName, onValueChange = { s = s.copy(vehicleName = it) },
                label = { Text("Name shown on the dashboard (e.g. Van 0417)") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.size(6.dp))
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("car", "van", "truck", "bus", "cab").forEach { t ->
                    FilterChip(selected = s.vehicleType == t, onClick = { s = s.copy(vehicleType = t) }, label = { Text(t) })
                }
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { vm.saveSettings(s) }) { Text("Save") }
            OutlinedButton(onClick = { s = saved }) { Text("Discard changes") }
        }
        Text(
            "Fleet Insight OBD · built for “From DTC Codes to Actionable Insights for Enterprise Vehicle Health " +
                "Management with oneAPI”, Anish Kumar (Zinier), oneAPI DevSummit 2026, 1 Dec 2026.",
            color = Palette.Soft, fontSize = 11.sp,
        )
        Spacer(Modifier.size(12.dp))
    }
}

@Composable
private fun UrlField(label: String, value: String, onChange: (String) -> Unit, onTest: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        OutlinedTextField(
            value = value, onValueChange = onChange, label = { Text(label) }, singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
            modifier = Modifier.weight(1f),
        )
        OutlinedButton(onClick = onTest, modifier = Modifier.padding(start = 6.dp)) { Text("Test") }
    }
}

@Composable
private fun NumberField(label: String, value: Int, onChange: (Int) -> Unit) {
    var text by remember(value) { mutableStateOf(value.toString()) }
    OutlinedTextField(
        value = text,
        onValueChange = { t -> text = t.filter { it.isDigit() }.take(6); text.toIntOrNull()?.let(onChange) },
        label = { Text(label) }, singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth(),
    )
}
