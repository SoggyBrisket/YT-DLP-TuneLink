package tunelink.android

import android.app.ForegroundServiceStartNotAllowedException
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.ServiceCompat
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import tunelink.media.Batch

/** Keeps the app running and the phone awake while many songs are downloaded, also with the screen off. */
class DownloadService : Service() {
    private var job: Job? = null
    private lateinit var wakeLock: PowerManager.WakeLock

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        wakeLock = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "tunelink:downloads")
        wakeLock.setReferenceCounted(false)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val manager = getSystemService(NotificationManager::class.java)
        val channel = NotificationChannel(CHANNEL, getString(R.string.download_channel), NotificationManager.IMPORTANCE_LOW)
        manager.createNotificationChannel(channel)
        val type = if (Build.VERSION.SDK_INT >= 29) ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC else 0
        ServiceCompat.startForeground(this, ID, notification(getString(R.string.app_name)), type)
        wakeLock.acquire(MAX_MILLIS)
        job?.cancel()
        val application = application as TuneLinkApplication
        job = application.scope.launch {
            application.app.filterNotNull().first().downloads.batch.collect {
                if (it == null || it.end != null) stopSelf() else manager.notify(ID, notification(describe(it)))
            }
        }
        return START_NOT_STICKY
    }

    /** Android 15 and newer allow this for six hours a day. The downloads go on for as long as the app runs. */
    override fun onTimeout(startId: Int, fgsType: Int) = stopSelf()

    private fun describe(b: Batch): String =
        getString(R.string.download_song, minOf(b.done + b.failed.size + 1, b.total), b.total)

    private fun notification(text: String): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_note)
            .setContentTitle(text)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
    }

    override fun onDestroy() {
        job?.cancel()
        wakeLock.release()
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL = "downloads"
        private const val ID = 3
        private const val MAX_MILLIS = 6 * 60 * 60 * 1000L

        fun start(context: Context) {
            try {
                context.startForegroundService(Intent(context, DownloadService::class.java))
            } catch (e: IllegalStateException) {
                // Android 12 and newer refuse this while the app is out of sight, and Android 15 when the six
                // hours are used up. The downloads still go on while something else keeps the app running.
                if (Build.VERSION.SDK_INT >= 31 && e !is ForegroundServiceStartNotAllowedException) throw e
            }
        }
    }
}
