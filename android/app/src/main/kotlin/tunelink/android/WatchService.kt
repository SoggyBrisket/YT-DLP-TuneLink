package tunelink.android

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Rect
import android.media.AudioManager
import coil3.SingletonImageLoader
import coil3.request.ImageRequest
import coil3.request.allowHardware
import coil3.size.Scale
import coil3.toBitmap
import com.google.android.gms.wearable.MessageEvent
import java.io.ByteArrayOutputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import tunelink.watch.Cover
import tunelink.watch.Loudness
import tunelink.watch.Shrinker
import tunelink.wear.MessageService

/** Gets what TuneLink on the watch says. Play services start it, also when the app isn't running. */
class WatchService : MessageService() {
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

/** Through Coil, which has the pictures from the web that the phone already showed. */
class SmallCovers(private val context: Context) : Shrinker {
    override suspend fun shrink(address: String): ByteArray? {
        val request = ImageRequest.Builder(context).data(address).size(SIDE).scale(Scale.FILL).allowHardware(false).build()
        val whole = SingletonImageLoader.get(context).execute(request).image?.toBitmap() ?: return null
        return withContext(Dispatchers.Default) {
            val side = minOf(whole.width, whole.height)
            val (x, y) = (whole.width - side) / 2 to (whole.height - side) / 2
            val small = Bitmap.createBitmap(SIDE, SIDE, Bitmap.Config.ARGB_8888)
            Canvas(small).drawBitmap(whole, Rect(x, y, x + side, y + side), Rect(0, 0, SIDE, SIDE), Paint(Paint.FILTER_BITMAP_FLAG))
            QUALITIES.firstNotNullOfOrNull { quality ->
                ByteArrayOutputStream().also { small.compress(Bitmap.CompressFormat.JPEG, quality, it) }.toByteArray()
                    .takeIf { it.size <= Cover.MAX_BYTES }
            }
        }
    }

    private companion object {
        /** Behind a dark layer on a screen of 456 pixels, more can't be seen. */
        const val SIDE = 320
        val QUALITIES = listOf(80, 50, 20)
    }
}
