package com.fleetinsight.obd

import android.content.Context
import com.fleetinsight.obd.data.SettingsRepository
import com.fleetinsight.obd.data.db.AppDatabase
import com.fleetinsight.obd.sync.SyncClient

/**
 * Minimal manual dependency injection: one instance of each long-lived object,
 * shared by the activity, the foreground service and the WorkManager job.
 */
object ServiceLocator {
    lateinit var appContext: Context
        private set

    val database: AppDatabase by lazy { AppDatabase.build(appContext) }
    val settings: SettingsRepository by lazy { SettingsRepository(appContext) }
    val syncClient: SyncClient by lazy { SyncClient(database.readingDao(), settings) }

    fun init(context: Context) {
        appContext = context.applicationContext
    }
}
