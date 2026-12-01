package com.fleetinsight.obd.service

import com.fleetinsight.obd.obd.DtcSet
import com.fleetinsight.obd.obd.FreezeFrame
import com.fleetinsight.obd.sync.SyncResult
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update

enum class ConnState { DISCONNECTED, CONNECTING, CONNECTED, RECONNECTING, ERROR }

/** Everything the home screen shows in real time. */
data class LiveState(
    val conn: ConnState = ConnState.DISCONNECTED,
    val device: String = "",
    val demo: Boolean = false,
    val adapter: String = "",
    val protocol: String = "",
    val vin: String? = null,
    val values: Map<String, Double> = emptyMap(),
    val lastUpdate: Long = 0L,
    val rounds: Long = 0L,
    val milOn: Boolean? = null,
    val dtcCount: Int? = null,
    val dtcs: DtcSet? = null,
    val freezeFrame: FreezeFrame? = null,
    val message: String? = null,
    val lastSync: SyncResult? = null,
)

/** Process-wide live state, written by [ObdService] and read by the UI. */
object LiveHub {
    private val _state = MutableStateFlow(LiveState())
    val state: StateFlow<LiveState> = _state

    fun update(fn: (LiveState) -> LiveState) = _state.update(fn)
}
