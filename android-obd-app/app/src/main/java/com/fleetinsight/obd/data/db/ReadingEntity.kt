package com.fleetinsight.obd.data.db

import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

/**
 * One timestamped diagnostic snapshot, buffered on the phone until the server
 * acknowledges it. The UUID `id` is sent to the server so retries never create
 * duplicates.
 */
@Entity(tableName = "readings", indices = [Index("synced"), Index("ts")])
data class ReadingEntity(
    @PrimaryKey val id: String,
    val vin: String,
    /** Capture time on the phone, epoch milliseconds. */
    val ts: Long,
    /** Decoded PIDs as JSON: {"rpm": 812, "coolant_c": 91, ...} using the server's canonical keys. */
    val pidsJson: String,
    val milOn: Boolean?,
    val dtcCount: Int?,
    /** {"stored": [...], "pending": [...], "permanent": [...]} when DTCs were read in this round, else null. */
    val dtcsJson: String?,
    /** {"dtc": "P0171", "pids": {...}} when a freeze frame was read in this round, else null. */
    val freezeJson: String?,
    val protocol: String?,
    val synced: Boolean = false,
    val syncedAt: Long? = null,
)
