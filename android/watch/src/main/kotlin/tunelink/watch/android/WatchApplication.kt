package tunelink.watch.android

import android.app.Application
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller.SessionParams
import android.os.Build
import android.os.SystemClock
import androidx.core.content.IntentCompat
import com.google.android.gms.wearable.MessageEvent
import com.google.android.gms.wearable.WearableListenerService
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import tunelink.Settings
import tunelink.phone.PackageUpdater
import tunelink.phone.PreferenceValues
import tunelink.update.Releases
import tunelink.update.Updates
import tunelink.update.WATCH_APP
import tunelink.watch.Line
import tunelink.watch.Remote
import tunelink.wear.PlayLine

class WatchApplication : Application() {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    val isOnScreen = MutableStateFlow(false)

    /** Tests put a pretended phone here, before the first look at [remote]. */
    var line: Line? = null
    val remote by lazy { Remote(scope, line ?: PlayLine(this), SystemClock::elapsedRealtime) }

    val updater by lazy {
        PackageUpdater(
            this, Intent(this, WatchUpdateReceiver::class.java),
            prepare = { if (Build.VERSION.SDK_INT >= 31) it.setRequireUserAction(SessionParams.USER_ACTION_NOT_REQUIRED) },
            // Android writes its answer into the intent, so it has to be changeable.
            pendingFlags = PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0,
            show = ::showWhenSeen,
        )
    }

    /** From GitHub, over the phone's connection or the watch's own Wi-Fi. */
    val updates by lazy {
        if (BuildConfig.DEBUG) return@lazy null
        Updates(
            scope, Settings(PreferenceValues(this)), BuildConfig.VERSION_NAME, Releases(name = WATCH_APP), updater,
            File(cacheDir, "update"),
        ).also { it.start() }
    }

    private fun showWhenSeen(page: Intent) {
        scope.launch(Dispatchers.Main) {
            isOnScreen.first { it }
            startActivity(page.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }
}

/** Gets what TuneLink on the phone says. */
class PhoneService : WearableListenerService() {
    override fun onMessageReceived(event: MessageEvent) =
        (application as WatchApplication).remote.heard(event.sourceNodeId, event.path, event.data ?: ByteArray(0))
}

/** Gets what the watch's installer says about an update of this app. */
class WatchUpdateReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val question = IntentCompat.getParcelableExtra(intent, Intent.EXTRA_INTENT, Intent::class.java)
        (context.applicationContext as WatchApplication).updater.answered(intent, question)
    }
}
