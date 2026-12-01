package com.fleetinsight.obd.ui

import android.annotation.SuppressLint
import android.app.Application
import android.bluetooth.BluetoothManager
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.fleetinsight.obd.ServiceLocator
import com.fleetinsight.obd.data.AppSettings
import com.fleetinsight.obd.service.LiveHub
import com.fleetinsight.obd.service.LiveState
import com.fleetinsight.obd.service.ObdService
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

data class PairedDevice(val name: String, val address: String, val looksLikeObd: Boolean)

class MainViewModel(app: Application) : AndroidViewModel(app) {

    val live: StateFlow<LiveState> = LiveHub.state
    val settings: StateFlow<AppSettings> =
        ServiceLocator.settings.flow.stateIn(viewModelScope, SharingStarted.Eagerly, AppSettings())
    val unsynced: StateFlow<Int> =
        ServiceLocator.database.readingDao().unsyncedCount().stateIn(viewModelScope, SharingStarted.Eagerly, 0)
    val total: StateFlow<Int> =
        ServiceLocator.database.readingDao().totalCount().stateIn(viewModelScope, SharingStarted.Eagerly, 0)

    val devices = MutableStateFlow<List<PairedDevice>>(emptyList())
    val toast = MutableStateFlow<String?>(null)

    /** Bonded (paired) Bluetooth devices; ELM327-looking names are listed first. */
    @SuppressLint("MissingPermission") // caller checks BLUETOOTH_CONNECT
    fun refreshDevices() {
        val adapter = getApplication<Application>().getSystemService(BluetoothManager::class.java)?.adapter
        if (adapter == null) { toast.value = "No Bluetooth on this device"; return }
        if (!adapter.isEnabled) { toast.value = "Turn Bluetooth on first" }
        val hints = listOf("OBD", "ELM", "VLINK", "V-LINK", "VGATE", "ICAR", "KONNWEI", "OBDLINK", "VEEPEAK", "CAR")
        devices.value = adapter.bondedDevices.orEmpty().map {
            val n = it.name ?: it.address
            PairedDevice(n, it.address, hints.any { h -> n.uppercase().contains(h) })
        }.sortedByDescending { it.looksLikeObd }
    }

    fun connect(device: PairedDevice) {
        viewModelScope.launch { ServiceLocator.settings.setDevice(device.address, device.name) }
        ObdService.start(getApplication(), device.address, device.name, demo = false)
    }

    fun connectDemo() = ObdService.start(getApplication(), "", "Demo vehicle", demo = true)

    fun disconnect() = ObdService.stop(getApplication())

    fun saveSettings(s: AppSettings) = viewModelScope.launch {
        ServiceLocator.settings.save(s)
        toast.value = "Settings saved"
    }

    fun syncNow() = viewModelScope.launch {
        val r = ServiceLocator.syncClient.sync()
        LiveHub.update { it.copy(lastSync = r) }
        toast.value = r.error?.let { "Sync failed: $it" } ?: "Uploaded ${r.sent} readings"
    }

    fun testServer(url: String) = viewModelScope.launch {
        toast.value = ServiceLocator.syncClient.testConnection(url).fold({ it }, { "Cannot reach $url: ${it.message}" })
    }
}

/** Refreshes the paired-device list once Bluetooth permission has been granted. */
fun MainViewModel.refreshDevicesIfAllowed(activity: android.app.Activity) {
    if (hasBluetoothPermission(activity)) refreshDevices()
}

fun hasBluetoothPermission(ctx: android.content.Context): Boolean =
    android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.S ||
        androidx.core.content.ContextCompat.checkSelfPermission(ctx, android.Manifest.permission.BLUETOOTH_CONNECT) ==
        android.content.pm.PackageManager.PERMISSION_GRANTED
