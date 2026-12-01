package com.fleetinsight.obd

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import com.fleetinsight.obd.sync.SyncWorker

/**
 * Application entry point.
 *
 * Creates the notification channel used by the foreground OBD service and
 * schedules the background sync job (WorkManager), so readings still buffered
 * on the phone reach the server even if the app was closed before syncing.
 */
class FleetInsightApp : Application() {

    override fun onCreate() {
        super.onCreate()
        ServiceLocator.init(this)

        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.channel_name),
            NotificationManager.IMPORTANCE_LOW
        ).apply { description = getString(R.string.channel_desc) }
        getSystemService(NotificationManager::class.java).createNotificationChannel(channel)

        SyncWorker.schedulePeriodic(this)
    }

    companion object {
        const val CHANNEL_ID = "obd_live"
    }
}
