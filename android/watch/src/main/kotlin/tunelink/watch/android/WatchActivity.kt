package tunelink.watch.android

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.Intent
import android.graphics.BitmapFactory
import android.os.Build
import android.os.Bundle
import android.speech.RecognizerIntent
import android.view.HapticFeedbackConstants
import android.view.InputDevice
import android.view.MotionEvent
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.unit.IntSize
import kotlin.math.abs
import tunelink.phone.PackageUpdater
import tunelink.ui.watch.LYRICS
import tunelink.ui.watch.PAGES
import tunelink.ui.watch.WatchRoot

class WatchActivity : ComponentActivity() {
    private val watch get() = application as WatchApplication
    private var turned by mutableIntStateOf(0)

    /** What the crown moved, short of a whole step. */
    private var rest = 0f

    @OptIn(ExperimentalFoundationApi::class)
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (savedInstanceState == null) listenIfAsked(intent)
        val screen = windowManager.maximumWindowMetrics.bounds
        setContent {
            val pager = rememberPagerState { PAGES }
            val view by watch.remote.state.collectAsState()
            // Lyrics that go dark after a few seconds are no use. Everywhere else the watch sleeps as usual.
            val stayOn = pager.currentPage == LYRICS && view.now?.isPlaying == true && view.words?.lyrics != null
            LaunchedEffect(stayOn) {
                if (stayOn) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }
            WatchRoot(
                watch.remote, remember { watch.updates }, BuildConfig.VERSION_NAME, pager, IntSize(screen.width(), screen.height()), turned,
                watch.headset,
                onSay = ::listen,
                onAllow = { if (Build.VERSION.SDK_INT >= 31) requestPermissions(arrayOf(Manifest.permission.BLUETOOTH_CONNECT), 0) },
            ) { jpeg -> BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size)?.asImageBitmap() }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        listenIfAsked(intent)
    }

    /** "TuneLink Voice" in the watch's list of apps, so that "Hey Google, open TuneLink Voice" listens at once. */
    private fun listenIfAsked(intent: Intent) {
        if (intent.component?.className?.endsWith(".VoiceCommand") == true) listen()
    }

    // The older way: the build's check refuses the newer one beside the old fragment library that microG brings.
    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != SPEECH) return
        data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()?.let(watch.remote::say)
    }

    private fun listen() {
        watch.remote.forgetAnswer()
        val ask = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE, "en-US") // the phone only knows English words
            .putExtra(RecognizerIntent.EXTRA_PROMPT, "“Next”, “pause”, or “play” and a name")
        try {
            startActivityForResult(ask, SPEECH)
        } catch (_: ActivityNotFoundException) {
            watch.remote.show("This watch has no speech input.")
        }
    }

    override fun onStart() {
        super.onStart()
        watch.isOnScreen.value = true
        watch.remote.open()
        watch.headset.open()
    }

    private val giveUpAsking = Runnable { watch.updater.giveUpAsking() }

    override fun onResume() {
        super.onResume()
        watch.headset.refresh() // also after Android's question about nearby devices
        window.decorView.postDelayed(giveUpAsking, PackageUpdater.UNANSWERED)
    }

    override fun onPause() {
        window.decorView.removeCallbacks(giveUpAsking)
        super.onPause()
    }

    override fun onStop() {
        watch.headset.close()
        watch.remote.close()
        watch.isOnScreen.value = false
        super.onStop()
    }

    /** The crown is the volume on every page. */
    override fun dispatchGenericMotionEvent(event: MotionEvent): Boolean {
        if (event.action != MotionEvent.ACTION_SCROLL || !event.isFromSource(InputDevice.SOURCE_ROTARY_ENCODER)) {
            return super.dispatchGenericMotionEvent(event)
        }
        rest -= event.getAxisValue(MotionEvent.AXIS_SCROLL) * STEPS
        if (abs(rest) >= 1) {
            val steps = rest.toInt()
            rest -= steps
            if (watch.remote.turn(steps)) window.decorView.performHapticFeedback(HapticFeedbackConstants.CLOCK_TICK)
            if (watch.remote.state.value.now != null) turned++
        }
        return true
    }

    private companion object {
        /** Steps of the volume for each notch of the crown. */
        const val STEPS = 1f
        const val SPEECH = 1
    }
}
