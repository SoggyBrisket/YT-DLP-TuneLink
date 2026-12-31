package tunelink.android

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller.SessionParams
import android.os.Build
import androidx.core.content.IntentCompat
import tunelink.phone.PackageUpdater

/** Gets what Android's installer says about an update of this app. */
class UpdateReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val question = IntentCompat.getParcelableExtra(intent, Intent.EXTRA_INTENT, Intent::class.java)
        (context.applicationContext as TuneLinkApplication).updater.answered(intent, question)
    }

    companion object {
        fun updater(context: Context, show: (Intent) -> Unit, refused: (String?) -> Unit) = PackageUpdater(
            context, Intent(context, UpdateReceiver::class.java),
            prepare = {
                // From Android 12 on, an app may renew itself without another question.
                if (Build.VERSION.SDK_INT >= 31) it.setRequireUserAction(SessionParams.USER_ACTION_NOT_REQUIRED)
            },
            // Android writes its answer into the intent, so it has to be changeable.
            pendingFlags = PendingIntent.FLAG_UPDATE_CURRENT or
                if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0,
            show = show,
            refused = refused,
        )
    }
}
