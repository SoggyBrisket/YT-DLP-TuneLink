package tunelink.android

import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import java.io.RandomAccessFile
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import tunelink.App
import tunelink.core.Track
import tunelink.play.Place
import tunelink.ui.Route

/** Folds and unfolds the phone while a song plays. Skipped on a phone that doesn't fold. */
@RunWith(AndroidJUnit4::class)
class FoldingTest {
    @get:Rule val rule = createAndroidComposeRule<MainActivity>()

    private val app: App by lazy {
        runBlocking { (rule.activity.application as TuneLinkApplication).app.filterNotNull().first() }
    }

    private fun shell(command: String): String {
        val answer = InstrumentationRegistry.getInstrumentation().uiAutomation.executeShellCommand(command)
        return android.os.ParcelFileDescriptor.AutoCloseInputStream(answer).use { it.reader().readText() }
    }

    private fun waitFor(what: String, condition: () -> Boolean) = rule.waitUntil("waiting for: $what", 20_000) { condition() }

    /** Folding a phone locks it, unless its settings say otherwise. This is the swipe up. */
    private fun wake() {
        shell("input keyevent KEYCODE_WAKEUP")
        shell("wm dismiss-keyguard")
    }

    private fun position(): Long {
        var now = 0L
        rule.runOnUiThread { now = app.player.positionMs }
        return now
    }

    private fun width() = rule.activity.resources.configuration.screenWidthDp

    /** The tests share one running app, so the last one may have left another page open. */
    @Before fun goHome() = rule.runOnUiThread { (rule.activity.application as TuneLinkApplication).nav.open(Route.Home) }

    @After fun letGo() {
        shell("cmd device_state state reset")
        wake()
        runBlocking { app.library.edit { if (tracks().any { it.id == SONG }) removeTrack(SONG) } }
    }

    @Test fun musicAndPageSurviveFolding() {
        val states = shell("cmd device_state print-states")
        assumeTrue("name='CLOSED'" in states && "name='OPENED'" in states)
        fun state(name: String) = Regex("identifier=(\\d+), name='$name'").find(states)!!.groupValues[1]

        val track = Track(SONG, "Folding Song", listOf("Mira Vale"), "Harbour Lights", 120_000)
        runBlocking {
            app.library.edit {
                addTrack(track)
                val file = File(app.audio.root, "new-fold").also { silence(it, seconds = 120) }
                app.audio.adopt(track.id, file, "audio/wav")
            }
        }
        waitFor("the song") { track.id in app.library.view.value.here }

        shell("cmd device_state state ${state("OPENED")}")
        wake()
        waitFor("the inner screen") { width() >= 600 }
        rule.onNode(hasText("Library") and !isSelected()).performClick()
        rule.waitUntil(20_000) { rule.onAllNodes(hasText("Folding Song")).fetchSemanticsNodes().isNotEmpty() }
        val activity = rule.activity
        rule.runOnUiThread { app.player.play(listOf(track), 0, Place.LIBRARY) }
        waitFor("music") { app.player.state.value.let { it.isPlaying && !it.isWaiting } }

        for ((name, inner) in listOf("CLOSED" to false, "OPENED" to true, "CLOSED" to false)) {
            shell("cmd device_state state ${state(name)}")
            val before = position()
            Thread.sleep(3_000) // perhaps behind the lock screen
            assertTrue("the music stopped on $name", app.player.state.value.isPlaying && position() > before)
            assertEquals(track.id, app.player.state.value.track?.id)
            wake()
            waitFor("the $name screen") { (width() >= 600) == inner }
            // Until the app is back in front there is no page to look at, which counts as an error.
            waitFor("the library on the $name screen") {
                runCatching { rule.onAllNodes(hasText("Library") and isSelected()).fetchSemanticsNodes().isNotEmpty() }.getOrDefault(false)
            }
            assertSame("the app was restarted", activity, rule.activity)
        }
        rule.runOnUiThread { app.player.toggle() }
    }

    private fun silence(file: File, seconds: Int) = RandomAccessFile(file, "rw").use { out ->
        val size = 22_050 * 2 * seconds
        fun int(v: Int) = out.write(byteArrayOf(v.toByte(), (v shr 8).toByte(), (v shr 16).toByte(), (v shr 24).toByte()))
        fun short(v: Int) = out.write(byteArrayOf(v.toByte(), (v shr 8).toByte()))
        out.write("RIFF".toByteArray()); int(36 + size); out.write("WAVEfmt ".toByteArray())
        int(16); short(1); short(1); int(22_050); int(44_100); short(2); short(16)
        out.write("data".toByteArray()); int(size)
        out.setLength(44L + size)
    }

    private companion object {
        val SONG = "file:" + "f".repeat(64)
    }
}
