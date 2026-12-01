package com.fleetinsight.obd.sync

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.fleetinsight.obd.ServiceLocator
import java.util.concurrent.TimeUnit

/**
 * Background upload when the app is not in the foreground.
 *
 * While the OBD service runs, it syncs on its own timer (the interval set in
 * Settings, down to 5 s). This worker is the safety net: Android only allows
 * periodic jobs every 15 minutes or more, so buffered data still reaches the
 * server after the service has stopped.
 */
class SyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    override suspend fun doWork(): Result {
        val r = ServiceLocator.syncClient.sync()
        return if (r.error == null || r.sent > 0) Result.success() else Result.retry()
    }

    companion object {
        private val constraints = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

        fun schedulePeriodic(context: Context) {
            val req = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES)
                .setConstraints(constraints)
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork("obd-sync", ExistingPeriodicWorkPolicy.KEEP, req)
        }

        fun syncNow(context: Context) {
            val req = OneTimeWorkRequestBuilder<SyncWorker>().setConstraints(constraints).build()
            WorkManager.getInstance(context).enqueueUniqueWork("obd-sync-now", ExistingWorkPolicy.REPLACE, req)
        }
    }
}
