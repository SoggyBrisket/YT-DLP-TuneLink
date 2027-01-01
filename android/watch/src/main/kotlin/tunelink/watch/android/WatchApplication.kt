package tunelink.watch.android

import android.app.Application
import android.app.PendingIntent
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller.SessionParams
import android.os.Build
import android.os.SystemClock
import androidx.core.content.IntentCompat
import com.google.android.gms.wearable.MessageEvent
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.Settings
import tunelink.headset.Ears
import tunelink.headset.WatchEars
import tunelink.phone.BluetoothEars
import tunelink.phone.PackageUpdater
import tunelink.phone.PreferenceValues
import tunelink.update.Releases
import tunelink.update.Updates
import tunelink.update.WATCH_APP
import tunelink.watch.Line
import tunelink.watch.Paths
import tunelink.watch.Remote
import tunelink.watch.SelfUpdate
import tunelink.watch.UpdateAsk
import tunelink.wear.MessageService
import tunelink.wear.PlayLine

class WatchApplication : Application() {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    val isOnScreen = MutableStateFlow(false)

    /** Tests put a pretended phone here, before the first look at [remote]. */
    var line: Line? = null
    private val air by lazy { line ?: PlayLine(this) }
    val remote by lazy { Remote(scope, air, SystemClock::elapsedRealtime) }

    /** The same for the watch's Bluetooth. */
    var ears: Ears? = null
    val headset by lazy { WatchEars(scope, air, ears ?: BluetoothEars(this)) }

    val updater: PackageUpdater by lazy {
        PackageUpdater(
            this, Intent(this, WatchUpdateReceiver::class.java),
            prepare = { if (Build.VERSION.SDK_INT >= 31) it.setRequireUserAction(SessionParams.USER_ACTION_NOT_REQUIRED) },
            // Android writes its answer into the intent, so it has to be changeable.
            pendingFlags = PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0,
            show = ::showWhenSeen,
            refused = { updates?.refused(it) },
        )
    }

    /** From GitHub. The app itself comes over the watch's own Wi-Fi if it can. */
    val updates: Updates? by lazy {
        if (BuildConfig.DEBUG) return@lazy null
        Updates(
            scope, Settings(PreferenceValues(this)), BuildConfig.VERSION_NAME, Releases(name = WATCH_APP, road = WifiRoad(this)), updater,
            File(cacheDir, "update"),
        ).also { it.start() }
    }

    val selfUpdate by lazy { SelfUpdate(air, BuildConfig.VERSION_NAME) { updates } }
    private var updating: Job? = null

    /** The phone said so. One at a time. */
    @Synchronized
    fun updateNow(): Job = updating?.takeIf { it.isActive } ?: scope.launch { selfUpdate.run() }.also { updating = it }

    /** The one that the phone last asked for, begun again only if Android ended the app since. */
    @Synchronized
    fun currentUpdate(): Job = updating ?: updateNow()

    private fun showWhenSeen(page: Intent) {
        scope.launch(Dispatchers.Main) {
            isOnScreen.first { it }
            startActivity(page.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }
}

/** Gets what TuneLink on the phone says. */
class PhoneService : MessageService() {
    override fun onMessageReceived(event: MessageEvent) {
        val application = application as WatchApplication
        val data = event.data ?: ByteArray(0)
        if (event.path == Paths.HEADSET) return application.headset.heard(event.sourceNodeId, data)
        if (event.path != Paths.UPDATE) return application.remote.heard(event.sourceNodeId, event.path, data)
        val ask = UpdateAsk.from(data) ?: return
        if (ask.isGo) {
            application.updateNow() // it says itself how far it is
            return UpdateJob.start(this)
        }
        application.scope.launch { application.selfUpdate.tell(event.sourceNodeId) }
    }
}

/** Keeps the app running for an update that was started on the phone. Without it, Android stops one that isn't in sight after seconds. */
class UpdateJob : JobService() {
    private var work: Job? = null

    override fun onStartJob(params: JobParameters): Boolean {
        val application = application as WatchApplication
        val update = application.currentUpdate().also { work = it }
        application.scope.launch {
            withTimeoutOrNull(LONGEST) { update.join() }
            update.cancel()
            jobFinished(params, false)
        }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        work?.cancel()
        (application as WatchApplication).updates?.cancel()
        return false
    }

    companion object {
        private const val LONGEST = 9 * 60_000L // Android ends such a job after ten minutes

        fun start(context: Context) {
            val jobs = context.getSystemService(JobScheduler::class.java)
            if (jobs.getPendingJob(1) != null) return // it runs or is about to
            fun job() = JobInfo.Builder(1, ComponentName(context, UpdateJob::class.java)).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            val atOnce = Build.VERSION.SDK_INT >= 31 && jobs.schedule(job().setExpedited(true).build()) == JobScheduler.RESULT_SUCCESS
            if (!atOnce) jobs.schedule(job().setOverrideDeadline(0).build())
        }
    }
}

/** The new version is there: tells the phone, whose person may be waiting for it. */
class ReplacedReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val application = context.applicationContext as WatchApplication
        val end = goAsync()
        application.scope.launch {
            try {
                withTimeoutOrNull(8_000) { application.selfUpdate.tell() }
            } finally {
                end.finish()
            }
        }
    }
}

/** Gets what the watch's installer says about an update of this app. */
class WatchUpdateReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val question = IntentCompat.getParcelableExtra(intent, Intent.EXTRA_INTENT, Intent::class.java)
        (context.applicationContext as WatchApplication).updater.answered(intent, question)
    }
}
