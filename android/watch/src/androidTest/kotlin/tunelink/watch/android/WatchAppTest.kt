package tunelink.watch.android

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Shader
import android.os.SystemClock
import android.view.InputDevice
import android.view.MotionEvent
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import androidx.lifecycle.Lifecycle
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.UiDevice
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.ExternalResource
import org.junit.rules.RuleChain
import org.junit.runner.RunWith
import tunelink.core.Lyrics
import tunelink.phone.BluetoothEars
import tunelink.update.Step
import tunelink.watch.Act
import tunelink.watch.Cover
import tunelink.watch.Line
import tunelink.watch.Node
import tunelink.watch.Now
import tunelink.watch.Paths
import tunelink.watch.Press
import tunelink.watch.Song
import tunelink.watch.UpdateAsk
import tunelink.watch.WatchVersion
import tunelink.watch.Words
import tunelink.wear.PlayLine

/** Runs on a watch or a virtual one, with a pretended phone. Pictures go to the app's folder, under "pictures". */
@RunWith(AndroidJUnit4::class)
class WatchAppTest {
    private val application = InstrumentationRegistry.getInstrumentation().targetContext.applicationContext as WatchApplication
    private val device = UiDevice.getInstance(InstrumentationRegistry.getInstrumentation())
    private val compose = createAndroidComposeRule<WatchActivity>()

    private object Phone : Line {
        lateinit var application: WatchApplication
        val presses = CopyOnWriteArrayList<Press>()
        val versions = CopyOnWriteArrayList<WatchVersion>()
        val said = CopyOnWriteArrayList<String>()
        @Volatile var now = Now()

        /** What the phone says then goes through this watch's real Play services, which can also send to itself. */
        @Volatile var real: Pair<PlayLine, String>? = null

        override suspend fun nodes() = listOf(Node(real?.second ?: "phone", "Pixel"))
        override suspend fun send(node: String, path: String, data: ByteArray): Boolean {
            real?.let { (line, self) -> return path != Paths.HELLO || line.send(self, Paths.NOW, now.toBytes()) }
            when (path) {
                Paths.HELLO -> tell()
                Paths.VERSION -> versions += WatchVersion.from(data)!!
                Paths.DO -> presses += Press.from(data)!!
                Paths.PICTURE -> application.remote.heard("phone", Paths.COVER, Cover(7, COVER).toBytes())
                Paths.SAY -> {
                    said += data.toString(Charsets.UTF_8)
                    application.remote.heard("phone", Paths.SAID, "Next song".toByteArray())
                }
                Paths.WORDS -> application.remote.heard("phone", Paths.LYRICS, Words(SONG.id, LYRICS).toBytes())
            }
            return true
        }

        fun tell() = application.remote.heard("phone", Paths.NOW, now.toBytes())
    }

    private val phone = object : ExternalResource() {
        override fun before() {
            Phone.application = application
            Phone.presses.clear()
            Phone.said.clear()
            Phone.now = Now(SONG, isPlaying = true, positionMs = 21_000, durationMs = 214_000, next = "Glass Orchard", volume = 9, loudest = 25, theme = "midnight")
            application.line = Phone
        }
    }

    @get:Rule val rules: RuleChain = RuleChain.outerRule(phone).around(compose)

    /** Not documented for apps, so a new Android may refuse it. */
    @Test fun androidLetsItConnectHeadsets() {
        val automation = InstrumentationRegistry.getInstrumentation().uiAutomation
        val context = application
        automation.executeShellCommand("cmd bluetooth_manager enable").close()
        automation.grantRuntimePermission(context.packageName, "android.permission.BLUETOOTH_CONNECT")
        val ears = BluetoothEars(context)
        for (i in 1..150) {
            ears.refresh()
            if (ears.isReady && ears.state.value.trouble == null) break
            Thread.sleep(200)
        }
        assertEquals(null, ears.state.value.trouble)
        assertTrue(ears.isReady)
        ears.connect("00:11:22:33:44:55") // nobody's, so nothing comes of it
        assertEquals(null, ears.state.value.trouble)
        ears.disconnect("00:11:22:33:44:55")
        assertEquals(null, ears.state.value.trouble)
    }

    private fun picture(name: String) {
        compose.waitForIdle()
        Thread.sleep(500)
        val folder = File(compose.activity.getExternalFilesDir(null), "pictures").apply { mkdirs() }
        val shot = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        File(folder, "watch-$name.png").outputStream().use { shot.compress(Bitmap.CompressFormat.PNG, 90, it) }
    }

    private fun waitForText(text: String) =
        compose.waitUntil("waiting for: $text", 15_000) { compose.onAllNodes(hasText(text)).fetchSemanticsNodes().isNotEmpty() }

    private fun waitFor(what: String, condition: () -> Boolean) = compose.waitUntil("waiting for: $what", 15_000, condition)

    private fun swipe(left: Boolean) {
        val (w, y) = device.displayWidth to device.displayHeight / 2
        if (left) device.swipe(w * 8 / 10, y, w * 2 / 10, y, 12) else device.swipe(w * 2 / 10, y, w * 9 / 10, y, 12)
        compose.waitForIdle()
    }

    @Test fun everyButtonReachesThePhone() {
        waitForText("Paper Lanterns")
        waitFor("the cover") { application.remote.state.value.cover != null }
        Thread.sleep(1_000)
        picture("player")
        for ((name, act) in listOf("Next" to Act.NEXT, "Previous" to Act.PREVIOUS, "Like" to Act.LIKE, "Dislike" to Act.DISLIKE, "Pause" to Act.PAUSE)) {
            Phone.presses.clear()
            compose.onNodeWithContentDescription(name).performClick()
            waitFor(name) { Phone.presses.any { it.act == act && it.songId == SONG.id } }
        }
        Phone.now = Phone.now.copy(song = SONG.copy(isUnsaved = true))
        Phone.tell()
        waitForText("Save")
        picture("unsaved")
        compose.onNode(hasText("Save")).performClick()
        waitFor("the save") { Phone.presses.any { it.act == Act.SAVE } }
    }

    @Test fun swipesThroughThePagesAndRightCloses() {
        waitForText("Paper Lanterns")
        swipe(left = true)
        waitForText("was floating out to land")
        picture("lyrics")
        swipe(left = true)
        waitForText("Smart shuffle")
        picture("more")
        swipe(left = false)
        waitForText("was floating out to land")
        swipe(left = false)
        waitFor("the player") { compose.onAllNodes(hasContentDescription("Pause")).fetchSemanticsNodes().isNotEmpty() }
        assertEquals("still open", Lifecycle.State.RESUMED, compose.activityRule.scenario.state)
        val activity = compose.activity
        device.swipe(4, device.displayHeight / 2, device.displayWidth * 9 / 10, device.displayHeight / 2, 12)
        val end = SystemClock.elapsedRealtime() + 10_000
        while (!activity.isFinishing && !activity.isDestroyed) {
            assertTrue("swiping right doesn't close the app", SystemClock.elapsedRealtime() < end)
            Thread.sleep(100)
        }
    }

    @Test fun whatIsSaidReachesThePhone_andItsAnswerShows() {
        waitForText("Paper Lanterns")
        application.remote.say("next")
        waitForText("Next song")
        picture("said")
        assertEquals(listOf("next"), Phone.said.toList())
    }

    /** "TuneLink Voice" is the second icon. What listens is Android's own, so it is only seen to come up. */
    @Test fun theVoiceIconListensAtOnce() {
        waitForText("Paper Lanterns")
        val name = "${application.packageName}/tunelink.watch.android.VoiceCommand"
        InstrumentationRegistry.getInstrumentation().uiAutomation
            .executeShellCommand("am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n $name").close()
        Thread.sleep(3_000)
        println("TuneLink watch: in front is ${device.currentPackageName}, the watch says ${application.remote.answered.value?.text}")
        picture("listening")
        assertTrue(
            "nothing listens and nothing says why",
            device.currentPackageName != application.packageName || application.remote.answered.value != null,
        )
        // It would stay on top of the next test, and take its swipes.
        val listens = device.currentPackageName
        if (listens != application.packageName) {
            InstrumentationRegistry.getInstrumentation().uiAutomation.executeShellCommand("am force-stop $listens").close()
            Thread.sleep(2_000)
        }
    }

    @Test fun theCrownIsTheVolume() {
        waitForText("Paper Lanterns")
        crown(-1f)
        waitFor("louder") { Phone.presses.any { it.act == Act.VOLUME && it.value == 10L } }
        picture("volume")
        repeat(3) { crown(1f) }
        waitFor("quieter") { Phone.presses.lastOrNull { it.act == Act.VOLUME }?.value == 7L }
    }

    private fun crown(scroll: Float) = compose.runOnUiThread {
        val time = SystemClock.uptimeMillis()
        val pointer = MotionEvent.PointerProperties().apply { id = 0 }
        val at = MotionEvent.PointerCoords().apply { setAxisValue(MotionEvent.AXIS_SCROLL, scroll) }
        val event = MotionEvent.obtain(
            time, time, MotionEvent.ACTION_SCROLL, 1, arrayOf(pointer), arrayOf(at), 0, 0, 1f, 1f, 0, 0,
            InputDevice.SOURCE_ROTARY_ENCODER, 0,
        )
        compose.activity.dispatchGenericMotionEvent(event)
    }

    /** Google's real Play services on the watch, without a phone. */
    @Test fun asksPlayServicesForAPhone() = runBlocking {
        val line = PlayLine(application)
        val self = line.self()
        println("TuneLink watch: this device is $self, phones: ${line.nodes()}")
        assertTrue("Play services don't answer", self != null)
        assertTrue("there is no such phone", !line.send("nobody", Paths.HELLO, ByteArray(0)))
    }

    @Test fun hearsThePhoneThroughPlayServices() {
        waitForText("Paper Lanterns")
        compose.activityRule.scenario.moveToState(Lifecycle.State.CREATED)
        val line = PlayLine(application)
        Phone.now = Phone.now.copy(song = SONG.copy(title = "Copper Wires"))
        Phone.real = line to runBlocking { line.self()!! }
        try {
            compose.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
            waitForText("Copper Wires")
        } finally {
            Phone.real = null
        }
    }

    /** The button on the phone, with the app closed here. The app is the newest, or GitHub refuses to answer its own
     *  machines, as it often does: the phone hears either. */
    @Test fun looksForAnUpdateWhenThePhoneSaysSo() {
        waitForText("Paper Lanterns")
        compose.activityRule.scenario.moveToState(Lifecycle.State.CREATED)
        Phone.versions.clear()
        val line = PlayLine(application)
        val self = runBlocking { line.self()!! }
        assertTrue(runBlocking { line.send(self, Paths.UPDATE, UpdateAsk(isGo = true).toBytes()) })
        val end = SystemClock.elapsedRealtime() + 40_000
        while (Phone.versions.none { it.step == Step.CHECKING } || Phone.versions.last().step != Step.NONE) {
            assertTrue("the phone only heard ${Phone.versions}", SystemClock.elapsedRealtime() < end)
            Thread.sleep(100)
        }
        println("TuneLink watch: ${Phone.versions}")
        assertEquals(BuildConfig.VERSION_NAME, Phone.versions.last().version)
        compose.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
    }

    @Test fun hearsWhyTheWatchRefusesAnUpdate() {
        val file = File(application.cacheDir, "broken.apk").apply { writeText("not an app") }
        val answer = AtomicReference<String?>()
        application.updater.install(file, answer::set)
        waitFor("the answer") { answer.get() != null }
    }

    private companion object {
        val SONG = Song("yt:aaaaaaaaaaa", "Paper Lanterns", "Mira Vale", 80, isUnsaved = false, words = 1, cover = 7)
        val COVER: ByteArray = ByteArrayOutputStream().also { out ->
            val picture = Bitmap.createBitmap(320, 320, Bitmap.Config.ARGB_8888)
            Canvas(picture).apply {
                drawPaint(Paint().apply { shader = LinearGradient(0f, 0f, 0f, 320f, 0xFFF2A65A.toInt(), 0xFF3B1F5B.toInt(), Shader.TileMode.CLAMP) })
                drawCircle(160f, 110f, 50f, Paint().apply { color = 0xFFFFE9A8.toInt() })
            }
            picture.compress(Bitmap.CompressFormat.JPEG, 80, out)
        }.toByteArray()
        val LYRICS = Lyrics(
            "[00:05.00]We left the harbour late\n[00:10.00]with paper in our hands\n[00:15.00]and every light we lit\n" +
                "[00:20.00]was floating out to land\n[01:28.00]\n[01:35.00]Oh, carry me home",
            timed = true, source = "Ann",
        )
    }
}
