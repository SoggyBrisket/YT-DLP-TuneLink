package tunelink.android

import android.content.Context
import android.media.AudioManager
import com.google.android.gms.wearable.MessageEvent
import com.google.android.gms.wearable.WearableListenerService
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import tunelink.watch.Loudness

/** Gets what TuneLink on the watch says. Play services start it, also when the app isn't running. */
class WatchService : WearableListenerService() {
    override fun onMessageReceived(event: MessageEvent) {
        val application = application as TuneLinkApplication
        application.scope.launch {
            application.app.filterNotNull().first() // the desk is there as soon as the app is
            application.watch.heard(event.sourceNodeId, event.path, event.data ?: ByteArray(0))
        }
    }
}

class PhoneLoudness(context: Context) : Loudness {
    private val audio = context.getSystemService(AudioManager::class.java)

    override var volume: Int
        get() = audio.getStreamVolume(AudioManager.STREAM_MUSIC)
        set(value) = try {
            audio.setStreamVolume(AudioManager.STREAM_MUSIC, value, 0)
        } catch (_: SecurityException) {
            // Do not disturb can forbid it. The watch then shows the old volume again.
        }

    override val loudest: Int get() = audio.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
}
