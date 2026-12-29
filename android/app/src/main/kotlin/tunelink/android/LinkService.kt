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
import androidx.core.app.ServiceCompat
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch

/** Keeps the app running while a PC is connected, so that it can sync, copy and stream. */
class LinkService : Service() {
    private var job: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val manager = getSystemService(NotificationManager::class.java)
        val channel = NotificationChannel(CHANNEL, getString(R.string.link_channel), NotificationManager.IMPORTANCE_LOW)
        manager.createNotificationChannel(channel)
        val type = if (Build.VERSION.SDK_INT >= 29) ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE else 0
        ServiceCompat.startForeground(this, ID, notification(getString(R.string.app_name)), type)
        job?.cancel()
        val application = application as TuneLinkApplication
        job = application.scope.launch {
            val app = application.app.filterNotNull().first()
            app.devices.view.map { all -> all.firstOrNull { it.isConnected }?.let(::describe) }
                .distinctUntilChanged()
                .collect { if (it == null) stopSelf() else manager.notify(ID, notification(it)) }
        }
        return START_NOT_STICKY
    }

    private fun describe(device: tunelink.devices.DeviceView): String {
        val copying = device.copying ?: return getString(R.string.link_connected, device.peer.name)
        return getString(R.string.link_copying, copying.song, copying.songs)
    }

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
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL = "link"
        private const val ID = 2

        fun start(context: Context) {
            try {
                context.startForegroundService(Intent(context, LinkService::class.java))
            } catch (e: IllegalStateException) {
                // Android 12 and newer refuse this while the app is out of sight. The link still works
                // for as long as something else, such as music, keeps the app running.
                if (Build.VERSION.SDK_INT >= 31 && e !is ForegroundServiceStartNotAllowedException) throw e
            }
        }
    }
}
