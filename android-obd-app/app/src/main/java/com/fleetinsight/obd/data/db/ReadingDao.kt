package com.fleetinsight.obd.data.db

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface ReadingDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insert(r: ReadingEntity)

    /** Oldest unsynced readings first, so the server receives them in time order. */
    @Query("SELECT * FROM readings WHERE synced = 0 ORDER BY ts ASC LIMIT :limit")
    suspend fun unsynced(limit: Int): List<ReadingEntity>

    @Query("UPDATE readings SET synced = 1, syncedAt = :at WHERE id IN (:ids)")
    suspend fun markSynced(ids: List<String>, at: Long)

    /** Only synced rows are ever deleted: nothing is lost while the server is unreachable. */
    @Query("DELETE FROM readings WHERE synced = 1 AND ts < :before")
    suspend fun purgeSynced(before: Long): Int

    @Query("SELECT COUNT(*) FROM readings WHERE synced = 0")
    fun unsyncedCount(): Flow<Int>

    @Query("SELECT COUNT(*) FROM readings")
    fun totalCount(): Flow<Int>
}
