package tunelink.android

import android.bluetooth.BluetoothManager
import android.graphics.Bitmap
import android.graphics.Color
import android.media.MediaCodecList
import android.media.MediaExtractor
import android.media.MediaFormat
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import android.webkit.CookieManager
import android.webkit.WebView
import android.view.ViewGroup
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.ComposeView
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToIndex
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.By
import androidx.test.uiautomator.BySelector
import androidx.test.uiautomator.UiDevice
import androidx.test.uiautomator.UiObject2
import androidx.test.uiautomator.Until
import java.io.File
import java.io.RandomAccessFile
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.ServerSocket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import java.util.regex.Pattern
import kotlin.math.PI
import kotlin.math.sin
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import tunelink.App
import tunelink.core.Track
import tunelink.link.IdentityFile
import tunelink.media.Renewal
import tunelink.phone.SecretFile
import tunelink.phone.SongDecoder
import tunelink.phone.WifiSockets
import tunelink.play.Coming
import tunelink.play.Meanwhile
import tunelink.play.Place
import tunelink.play.Sleep
import tunelink.play.SongReader
import tunelink.ui.LocalPlatform
import tunelink.ui.Picture
import tunelink.ui.Route
import tunelink.ui.SettingsTab
import tunelink.watch.Act
import tunelink.watch.Paths
import tunelink.watch.Press
import tunelink.wear.PlayLine
import tunelink.wifi.HomeNetwork

/**
 * Runs on a phone or a virtual one, folded and unfolded. YouTube and a PC aren't needed. Pictures of
 * the screen go to the app's own folder on the storage, under "pictures".
 */
@RunWith(AndroidJUnit4::class)
class AppTest {
    @get:Rule val rule = createAndroidComposeRule<MainActivity>()

    private val application get() = rule.activity.application as TuneLinkApplication
    private val app: App by lazy { runBlocking { application.app.filterNotNull().first() } }

    /** The tests share one running app, so the last one may have left another page open. */
    @Before fun goHome() = rule.runOnUiThread { application.nav.open(Route.Home) }

    private fun waitFor(what: String, condition: () -> Boolean) = rule.waitUntil("waiting for: $what", 20_000) { condition() }

    private fun picture(name: String) {
        rule.waitForIdle()
        Thread.sleep(700) // Compose is done before the screen shows it
        val folder = File(rule.activity.getExternalFilesDir(null), "pictures").apply { mkdirs() }
        val shot = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        val shape = if (rule.activity.resources.configuration.screenWidthDp >= 600) "unfolded" else "folded"
        File(folder, "$shape-$name.png").outputStream().use { shot.compress(Bitmap.CompressFormat.PNG, 90, it) }
    }

    /** Songs of real sound, so that the player has something to play. */
    private fun addSongs() = runBlocking {
        app.library.edit {
            removedPlaylists() // opens the database
            val playlist = playlists().find { it.name == "Late night drive" }?.id ?: createPlaylist("Late night drive")
            for ((i, title) in TITLES.withIndex()) {
                val track = Track("file:" + "%064d".format(i), title, listOf("Mira Vale"), "Harbour Lights", 8_000)
                addTrack(track)
                if (items(playlist).none { it.track.id == track.id }) addToPlaylist(playlist, track)
                val file = File(app.audio.root, "new-$i")
                writeTone(file, 220.0 * (i + 2) / 2, seconds = 8)
                app.audio.adopt(track.id, file, "audio/wav")
            }
        }
        waitFor("the songs") { app.library.view.value.here.size >= TITLES.size }
    }

    @Test fun hearsWhyAndroidRefusesAnUpdate() {
        val file = File(rule.activity.cacheDir, "broken.apk").apply { writeText("not an app") }
        val answer = AtomicReference<String?>()
        application.updater.install(file, answer::set)
        waitFor("Android's answer") { answer.get() != null }
    }

    @Test fun playsAListAndCountsVotes() {
        addSongs()
        rule.onNode(hasText("Library") and !isSelected()).performClick()
        rule.waitUntil(20_000) { rule.onAllNodes(hasText("Copper Wires")).fetchSemanticsNodes().isNotEmpty() }
        picture("library")
        rule.onAllNodesWithText("Copper Wires").onFirst().performClick() // the queue can show it too
        waitFor("music") { app.player.state.value.let { it.isPlaying && !it.isWaiting && it.track?.title == "Copper Wires" } }
        assertEquals(TITLES.size, app.player.state.value.queue.size)

        val track = app.player.state.value.track!!
        val before = app.library.view.value.score(track.id)
        app.vote(track, like = true)
        waitFor("the vote") { app.library.view.value.score(track.id) == before + 10 }
        picture("playing")
        rule.runOnUiThread { application.nav.isPlayerOpen = true }
        picture("now-playing")
        rule.runOnUiThread { application.nav.isPlayerOpen = false }

        rule.runOnUiThread { app.player.next() }
        waitFor("the next song") { app.player.state.value.track?.id != track.id }
        waitFor("its sound") { app.player.state.value.let { it.isPlaying && !it.isWaiting } }
        rule.runOnUiThread { app.player.toggle() }
        waitFor("silence") { !app.player.state.value.isPlaying }
    }

    /** Everything is real except yt-dlp. Its stand-in writes a tone of 40 seconds, and rests after the first 8. */
    @Test fun playsASongWhileItArrivesAndSavesIt() {
        runBlocking { app.youtube.account() } // starts the helper, which unpacks yt-dlp
        val ytdlp = rule.activity.noBackupFilesDir.walk().first { it.isFile && it.name == "yt-dlp" }
        val real = ytdlp.readBytes()
        val tone = File(rule.activity.cacheDir, "tone").also { writeTone(it, 330.0, seconds = 40) }
        val track = Track("yt:p%010d".format(System.nanoTime() / 1000 % 10_000_000_000), "Half here", listOf("Mira Vale"), null, 40_000)
        fun hears() = app.player.state.value.let { it.track?.id == track.id && it.isPlaying && !it.isWaiting }
        try {
            shell("svc wifi disable")
            shell("svc data disable")
            ytdlp.writeText(SLOW_YTDLP.replace("TONE", tone.path))
            rule.runOnUiThread { app.player.play(listOf(track), 0, Place("x", "Search")) }
            waitQuietly("its start") { hears() }
            assertTrue("it plays before all of it is here", !app.played.isHere(track.id))
            picture("unsaved")
            rule.runOnUiThread { app.player.seekTo(30_000) }
            waitQuietly("the rest") { app.played.isHere(track.id) }
            waitQuietly("the place that wasn't here yet") { hears() && rule.runOnUiThread<Long> { app.player.positionMs } >= 30_000 }
            assertNull("playing isn't saving", app.audio.find(track.id))

            ytdlp.writeText("raise SystemExit(1)") // saving must not ask again
            app.save(track)
            waitQuietly("the saved song") { app.audio.find(track.id) != null }
            waitFor("the library") { !app.isUnsaved(track.id) && app.library.view.value.tracks.any { it.id == track.id } }
        } finally {
            ytdlp.writeBytes(real)
            shell("svc wifi enable")
            shell("svc data enable")
            rule.runOnUiThread { if (app.player.state.value.isPlaying) app.player.toggle() }
            runBlocking { app.library.edit { removeTrack(track.id) } } // other tests count the songs
        }
    }

    /** YouTube's ads are 8 seconds long here. Everything is real except yt-dlp. */
    @Test fun thereIsNoSilenceWhileASongIsOnItsWay() {
        runBlocking { app.youtube.account() } // starts the helper, which unpacks yt-dlp
        val ytdlp = rule.activity.noBackupFilesDir.walk().first { it.isFile && it.name == "yt-dlp" }
        val real = ytdlp.readBytes()
        val tone = File(rule.activity.cacheDir, "tone").also { writeTone(it, 330.0, seconds = 40) }
        val saved = Track("file:" + "%064d".format(99), "Two Minutes", listOf("Mira Vale"), "Harbour Lights", 120_000)
        val base = System.nanoTime() / 1000 % 100_000_000
        val away = List(6) { Track("yt:w%09d%d".format(base, it), "Away $it", listOf("Mira Vale"), null, 40_000) }
        fun now() = app.player.state.value
        fun hears(track: Track) = now().let { it.track?.id == track.id && it.isPlaying && !it.isWaiting && it.coming == null }
        fun awaits(track: Track, meanwhile: Meanwhile) = now().coming == Coming(track, meanwhile)
        fun play(vararg tracks: Track) = rule.runOnUiThread { app.player.play(tracks.toList(), 0, Place(null, "Album", tracks.toList())) }
        try {
            shell("svc wifi disable")
            shell("svc data disable")
            ytdlp.writeText(LATE_YTDLP.replace("TONE", tone.path))
            runBlocking {
                app.library.edit { addTrack(saved) }
                app.audio.adopt(saved.id, File(app.audio.root, "new-99").also { writeTone(it, 440.0, seconds = 120) }, "audio/wav")
                app.library.reload()
            }
            waitQuietly("the saved song's file") { saved.id in app.library.view.value.here }

            play(saved)
            waitQuietly("music") { hears(saved) }
            play(away[0], away[1])
            assertTrue("${now()}", awaits(away[0], Meanwhile.THIS_SONG) && now().track == saved)
            waitQuietly("the countdown") { app.played.heldSeconds(away[0].id) > 0 }
            picture("coming")
            var goesOn = true
            waitQuietly("the picked song") {
                val s = now()
                if (s.coming != null && !(s.track == saved && s.isPlaying && !s.isWaiting)) goesOn = false
                hears(away[0])
            }
            assertTrue("the old song went on", goesOn)

            waitQuietly("the next song, long before its turn") { app.played.isHere(away[1].id) }
            assertTrue(rule.runOnUiThread<Long> { app.player.positionMs } < 25_000)
            shell("input keyevent KEYCODE_MEDIA_NEXT")
            waitQuietly("the song after the key") { hears(away[1]) }

            // The same with keys, which reach the player through Android.
            play(saved, away[2], away[3])
            waitQuietly("music again") { hears(saved) }
            shell("input keyevent KEYCODE_MEDIA_NEXT")
            waitQuietly("the wait for one") { awaits(away[2], Meanwhile.THIS_SONG) }
            shell("input keyevent KEYCODE_MEDIA_NEXT")
            waitQuietly("the wait for the other") { awaits(away[3], Meanwhile.THIS_SONG) }
            shell("input keyevent KEYCODE_MEDIA_PREVIOUS")
            waitQuietly("the way back") { hears(saved) }

            // The song that plays ends first.
            play(away[4])
            rule.runOnUiThread { app.player.seekTo(119_000) }
            waitQuietly("silence") { awaits(away[4], Meanwhile.NOTHING) }
            rule.runOnUiThread { app.player.stopWaiting() }
            waitQuietly("its end") { now().let { it.coming == null && !it.isPlaying && it.track == away[4] } }

            play(away[5])
            waitQuietly("a saved song in the silence") { awaits(away[5], Meanwhile.SAVED_SONG) && now().let { it.isPlaying && !it.isWaiting } }
            picture("filling")
            waitQuietly("the song itself") { hears(away[5]) }
            assertEquals(listOf(away[5]), now().queue)
        } finally {
            ytdlp.writeBytes(real)
            shell("svc wifi enable")
            shell("svc data enable")
            rule.runOnUiThread {
                app.player.stopWaiting()
                if (app.player.state.value.isPlaying) app.player.toggle()
            }
            runBlocking { app.library.edit { removeTrack(saved.id) } } // other tests count the songs
        }
    }

    @Test fun theSleepTimerStopsAtTheEndOfTheSong() {
        addSongs()
        val songs = app.library.view.value.tracks.take(2)
        fun now() = app.player.state.value
        fun hears(track: Track) = now().let { it.track?.id == track.id && it.isPlaying && !it.isWaiting }
        for (first in 0..1) { // in the middle of a list, and at its end
            rule.runOnUiThread {
                app.player.play(songs, first, Place.LIBRARY)
                app.sleep.atSongEnd()
            }
            waitFor("song $first") { hears(songs[first]) }
            waitFor("silence after it") { !now().isPlaying && app.sleep.state.value == Sleep.Off }
            Thread.sleep(1500)
            assertTrue("${now()}", !now().isPlaying && now().track?.id == songs[first].id)
        }
        rule.runOnUiThread { app.player.play(songs, 0, Place.LIBRARY) }
        waitFor("the second song after the first, as always") { hears(songs[1]) }
        app.player.pause()
        waitFor("silence") { !now().isPlaying }
    }

    /** The PC's measure() says the same of these files. */
    @Test fun hearsHowLoudEveryKindOfFileIs() {
        val assets = InstrumentationRegistry.getInstrumentation().context.assets
        for ((name, lufs) in LEVELS) {
            val file = File(rule.activity.cacheDir, name).apply { outputStream().use { assets.open(name).copyTo(it) } }
            if (!hasDecoder(file)) continue
            val data = file.readBytes()
            val song = object : SongReader {
                override val size = data.size.toLong()
                override fun read(position: Long, into: ByteArray, offset: Int, length: Int): Int {
                    val n = minOf(length, data.size - position.toInt())
                    data.copyInto(into, offset, position.toInt(), position.toInt() + n)
                    return n
                }
                override fun close() = Unit
            }
            assertEquals(name, lufs, SongDecoder.listen(song).loudness, 0.5)
        }
    }

    @Test fun playsLoudAndQuietSongsAlike() {
        val songs = listOf(24_000, 3_000).mapIndexed { i, peak ->
            val track = Track("file:" + "%064d".format(70 + i), "Level $i", listOf("Mira Vale"), null, 20_000)
            runBlocking {
                app.library.edit { addTrack(track) }
                app.audio.adopt(track.id, File(app.audio.root, "new-7$i").also { writeTone(it, 1000.0, seconds = 20, peak) }, "audio/wav")
                app.library.reload()
            }
            track
        }
        fun volume() = rule.runOnUiThread<Float> { application.player.exo.volume }
        try {
            rule.runOnUiThread { app.player.play(songs, 0, Place.LIBRARY) }
            waitQuietly("both levels") { songs.none { app.levels.needs(it.id) } }
            val (loud, quiet) = songs.map { app.levels.gain(it.id) }
            assertTrue("$loud $quiet", loud < 0.3f && quiet == 1f)
            waitQuietly("the loud song's volume") { volume() == loud }
            rule.runOnUiThread { app.player.next() }
            waitQuietly("the quiet song") { app.player.state.value.track == songs[1] && volume() == quiet }
            rule.runOnUiThread { app.player.jumpTo(0) }
            waitQuietly("the loud song again") { app.player.state.value.track == songs[0] && volume() == loud }
            app.settings.evenVolume.set(false)
            waitQuietly("the switch") { volume() == 1f }
        } finally {
            app.settings.evenVolume.set(true)
            rule.runOnUiThread { if (app.player.state.value.isPlaying) app.player.toggle() }
            runBlocking { app.library.edit { songs.forEach { removeTrack(it.id) } } } // other tests count the songs
        }
    }

    @Test fun smartShuffleGoesOnByItself() {
        addSongs()
        rule.runOnUiThread { app.player.playSmart(Place.LIBRARY) }
        waitFor("a drawn song and the one after it") { app.player.state.value.let { it.isSmart && it.queue.size == 2 } }
        val first = app.player.state.value.track
        rule.runOnUiThread { app.player.seekTo(7_500) }
        waitFor("the next song") { app.player.state.value.let { it.index == 1 && it.queue.size == 3 } }
        assertTrue(app.player.state.value.track != first)
        rule.runOnUiThread { app.player.play(app.library.view.value.tracks, 0, Place.LIBRARY) }
        waitFor("its end") { !app.player.state.value.isSmart }
        rule.runOnUiThread { app.player.toggle() }
    }

    @Test fun everyPageOpens() {
        addSongs()
        picture("home")
        for (page in listOf("Search", "Library", "Devices")) {
            rule.onNode(hasText(page) and !isSelected()).performClick()
            picture(page.lowercase())
        }
        rule.onNode(hasText("Home") and !isSelected()).performClick()
        rule.waitForIdle()
        val gear = rule.onAllNodes(hasContentDescription("Settings")).fetchSemanticsNodes()
        if (gear.isNotEmpty()) rule.onNodeWithContentDescription("Settings").performClick() else rule.onNodeWithText("Settings").performClick()
        rule.onNodeWithText("Play songs from YouTube when the queue reaches them").assertExists() // what is further down isn't made yet
        rule.onNode(hasText("Storage") and !isSelected()).performClick()
        waitFor("the sizes on the storage tab") { rule.onAllNodesWithText("Space for pictures").fetchSemanticsNodes().isNotEmpty() }
        picture("settings")
    }

    @Test fun pythonStartsAndAnswers() {
        // Search needs the internet; whether anyone is signed in does not.
        app.lookAtAccount()
        waitFor("the helper") { app.account.value != null }
    }

    /** Google isn't asked without a sign-in. A page that doesn't load must not look like an ended one. */
    @Test fun theBrowserTellsTroubleFromAnEndedSignIn() {
        val cookies = CookieManager.getInstance()
        val browser = SignInBrowser(rule.activity)
        try {
            val empty = runBlocking { browser.forget(); browser.renew() }
            assertTrue("$empty", empty is Renewal.Ended)
            cookies.setCookie("https://music.youtube.com", "__Secure-3PAPISID=made-up; Secure; Path=/")
            shell("svc wifi disable")
            shell("svc data disable")
            val offline = runBlocking { browser.renew() }
            assertTrue("$offline", offline is Renewal.Unclear)
        } finally {
            shell("svc wifi enable")
            shell("svc data enable")
            runBlocking { browser.forget() }
        }
    }

    /** The sign-in's pages are stood in for by made-up cookies and a made-up page at the real address. */
    @Test fun theBrowserHandsOverTheNewestCookiesAndThenCloses() {
        val cookies = CookieManager.getInstance()
        val found = AtomicReference<String>()
        val times = AtomicInteger()
        val view = AtomicReference<WebView>()
        rule.runOnUiThread {
            view.set(WebView(rule.activity))
            SignInBrowser.prepare(view.get()) { found.set(it); times.incrementAndGet() }
            cookies.setCookie("https://music.youtube.com", "__Secure-3PAPISID=made-up; Secure; Path=/")
            cookies.setCookie("https://music.youtube.com", "TURN=old; Secure; Path=/")
            val page = "<script>setTimeout(() => document.cookie = 'TURN=new; Secure; Path=/', 300)</script>"
            view.get().loadDataWithBaseURL("https://music.youtube.com/", page, "text/html", "utf-8", "https://music.youtube.com/")
        }
        try {
            waitFor("the cookies") { found.get() != null }
            assertTrue(found.get(), "TURN=new" in found.get() && "made-up" in found.get())
            Thread.sleep(2500)
            assertEquals(1, times.get())
            rule.runOnUiThread { assertEquals("about:blank", view.get().url) }
        } finally {
            rule.runOnUiThread { view.get().destroy() }
            runBlocking { SignInBrowser(rule.activity).forget() }
        }
    }

    /**
     * Everything is real except yt-dlp, which a small script stands in for, and the network is off, so
     * nothing is asked of YouTube. A test keeps its app running, so this can't show that Android would;
     * it does show that the service holds the phone awake, and lets go at the end.
     */
    @Test fun manyDownloadsGoOnWithTheScreenOff() {
        runBlocking { app.youtube.account() } // starts the helper, which unpacks yt-dlp
        val ytdlp = rule.activity.noBackupFilesDir.walk().first { it.isFile && it.name == "yt-dlp" }
        val real = ytdlp.readBytes()
        val power = rule.activity.getSystemService(PowerManager::class.java)
        val name = "${rule.activity.packageName}/${DownloadService::class.java.name}"
        fun service() = shell("dumpsys activity services $name")
        fun isAwake() = "tunelink:downloads" in shell("dumpsys power").substringAfter("Wake Locks:").substringBefore("Suspend Blockers:")
        val songs = List(3) { Track("yt:t%09d%d".format(System.nanoTime() / 1000 % 1_000_000_000, it), "Song $it", listOf("Mira Vale")) }
        try {
            shell("svc wifi disable")
            shell("svc data disable")
            ytdlp.writeText(FAKE_YTDLP)
            app.downloadInTurn(songs)
            waitQuietly("the service") { "isForeground=true" in service() }
            shell("input keyevent KEYCODE_SLEEP")
            waitQuietly("the dark") { !power.isInteractive }
            val before = app.downloads.batch.value!!
            assertTrue("$before", before.end == null && before.done < songs.size)
            assertTrue("the phone stays awake", isAwake())
            waitQuietly("all songs") { app.downloads.batch.value?.end != null }
            assertEquals("3 of 3 songs downloaded.", app.downloads.batch.value!!.end)
            assertTrue("still dark", !power.isInteractive)
            assertTrue(songs.all { app.audio.find(it.id) != null })
            waitQuietly("the service's end") { "isForeground=true" !in service() }
            waitQuietly("the phone may sleep") { !isAwake() }
        } finally {
            ytdlp.writeBytes(real)
            shell("svc wifi enable")
            shell("svc data enable")
            shell("input keyevent KEYCODE_WAKEUP")
            shell("wm dismiss-keyguard")
            app.downloads.stopAll()
            app.downloads.forgetBatch()
            runBlocking { app.library.edit { songs.forEach { removeTrack(it.id) } } } // other tests count the songs
            waitQuietly("the light") { power.isInteractive }
        }
    }

    /** Through Android's own file picker. Then every type that the app takes has to play. */
    @Test fun importsMusicFromThePhone() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val device = UiDevice.getInstance(instrumentation)
        val own = File(rule.activity.getExternalFilesDir(null), "from").apply { deleteRecursively() }
        val inside = File(own, "Old").apply { mkdirs() }
        val types = listOf("mp3", "m4a", "flac", "ogg", "opus", "webm")
        for (type in types) instrumentation.context.assets.open("tone.$type").use { from ->
            File(inside, "01 - Mira Vale - A $type song.$type").outputStream().use(from::copyTo)
        }
        writeTone(File(own, "A wav song.wav"), 330.0, seconds = 3)
        instrumentation.context.assets.open("lossless.m4a").use { from -> File(own, "Lossless.m4a").outputStream().use(from::copyTo) }
        File(own, "Ancient.wma").writeText("x")
        val place = "/sdcard/Music/Bandcamp"
        shell("rm -r $place")
        shell("cp -r ${own.path} $place")
        fun originals() = shell("find $place -type f -exec md5sum {} +").lines().sorted()
        val before = originals()
        assertEquals("$before", 9, before.count { it.isNotBlank() })
        fun ours() = app.library.view.value.tracks.filter { it.id.startsWith("file:") && it.title.endsWith(" song") }
        fun find(what: String, by: BySelector): UiObject2 {
            repeat(15) {
                device.wait(Until.findObject(by), 2_000)?.let { return it }
                // Android's own home screen can be too slow while the virtual phone starts, and that message covers all.
                device.findObject(By.res("android:id/aerr_wait"))?.click()
            }
            picture("import-lost")
            throw AssertionError("not on the screen: $what")
        }
        val yes = By.res("android:id/button1") // the picker's main button, whatever it says
        fun choose(what: String) {
            rule.onNodeWithText("Import").performClick()
            rule.onNodeWithText(what).performClick()
        }
        try {
            rule.onNode(hasText("Library") and !isSelected()).performClick()
            choose("Choose a folder")
            find("the folder", By.text("Bandcamp")).click()
            find("the folder's own page", By.text("Old"))
            Thread.sleep(700)
            device.takeScreenshot(File(File(rule.activity.getExternalFilesDir(null), "pictures").apply { mkdirs() }, "import-picker.png"))
            find("Use this folder", yes).click()
            find("Allow", By.text(Pattern.compile("allow", Pattern.CASE_INSENSITIVE))).click()
            waitQuietly("the question") { app.imports.state.value?.question != null }
            assertEquals("Bandcamp" to 9, app.imports.state.value!!.question!!.let { it.folder to it.files })
            device.wait(Until.hasObject(By.textContains("Import 9 files")), 20_000)
            picture("import-question")
            rule.onNode(hasText("Import") and hasAnyAncestor(isDialog())).performClick()
            waitQuietly("the import") { app.imports.state.value?.end != null }
            val end = app.imports.state.value!!
            assertEquals("$end", 7, end.added)
            assertEquals("$end", setOf("Lossless.m4a", "Ancient.wma"), end.failed.map { it.first }.toSet())
            waitFor("the songs") { ours().size == 7 }
            picture("import-done")
            assertEquals("the originals are as they were", before, originals())
            waitQuietly("the service's end") { "isForeground=true" !in shell("dumpsys activity services ${DownloadService::class.java.name}") }

            for (song in ours()) {
                assertTrue("Android can play ${song.title}", hasDecoder(app.audio.find(song.id)!!))
                rule.runOnUiThread { app.player.play(listOf(song), 0, Place("x", "Library")) }
                waitQuietly(song.title) { app.player.state.value.let { it.track?.id == song.id && it.isPlaying && !it.isWaiting } }
            }

            rule.runOnUiThread { app.imports.forget() }
            choose("Choose files")
            find("a file", By.textStartsWith("A wav song")).click() // the picker opens where it was last
            waitQuietly("the second import") { app.imports.state.value?.end != null }
            assertEquals("${app.imports.state.value}", 1, app.imports.state.value!!.known)
        } finally {
            shell("rm -r $place")
            own.deleteRecursively()
            rule.runOnUiThread {
                app.imports.stop()
                app.imports.forget()
                if (app.player.state.value.isPlaying) app.player.toggle()
            }
            runBlocking { app.library.edit { ours().forEach { removeTrack(it.id) } } } // other tests count the songs
        }
    }

    /** Through Android's own pages for saving and choosing a file. */
    @Test fun savesABackupAndBringsItBack() {
        addSongs()
        val device = UiDevice.getInstance(InstrumentationRegistry.getInstrumentation())
        fun find(what: String, by: BySelector): UiObject2 = device.wait(Until.findObject(by), 30_000) ?: run {
            picture("backup-lost")
            throw AssertionError("not on the screen: $what")
        }
        fun said(begin: String) = waitQuietly(begin) { app.note.value?.text?.startsWith(begin) == true }
        val song = app.library.view.value.tracks.first { it.title == "Copper Wires" }
        try {
            rule.runOnUiThread {
                application.nav.settingsTab = SettingsTab.STORAGE
                application.nav.open(Route.Settings)
            }
            rule.onNode(hasScrollToNodeAction() and hasAnyDescendant(hasText("Songs and pictures")))
                .performScrollToIndex(4) // the panel "Backup". Looking for its text loses the list once the heading is out of sight
            picture("backup")
            rule.onNodeWithText("Save a backup").performClick()
            find("Save", By.res("android:id/button1")).click()
            said("Saved a backup with")
            app.remove(song)
            waitQuietly("the removal") { song.id !in app.library.view.value.trackIds }
            rule.onNodeWithText("Restore a backup").performClick()
            find("the backup", By.textStartsWith("TuneLink 20")).click()
            waitQuietly("the question") { app.backups.question.value != null }
            rule.onNodeWithText("Restore the backup from", substring = true).assertExists() // UiAutomator doesn't see Compose's dialogs
            picture("backup-question")
            rule.onNode(hasText("Restore") and hasAnyAncestor(isDialog())).performClick()
            said("Brought back 1 song")
            assertTrue(song.id in app.library.view.value.trackIds)
        } finally {
            shell("find /sdcard/Download /sdcard/Documents -name *.tunelink.json -delete")
            runBlocking { app.library.edit { addTrack(song) } }
        }
    }

    private fun hasDecoder(file: File): Boolean {
        val reader = MediaExtractor().apply { setDataSource(file.path) }
        try {
            val sound = (0 until reader.trackCount).map(reader::getTrackFormat)
                .first { it.getString(MediaFormat.KEY_MIME)!!.startsWith("audio/") }
            return sound.getString(MediaFormat.KEY_MIME) == "audio/raw" || MediaCodecList(MediaCodecList.REGULAR_CODECS).findDecoderForFormat(sound) != null
        } finally {
            reader.release()
        }
    }

    private fun shell(command: String): String {
        val answer = InstrumentationRegistry.getInstrumentation().uiAutomation.executeShellCommand(command)
        return ParcelFileDescriptor.AutoCloseInputStream(answer).use { it.readBytes().decodeToString() }
    }

    /** Without a look at the screen, which draws nothing while it is off. */
    private fun waitQuietly(what: String, condition: () -> Boolean) {
        val end = System.currentTimeMillis() + 120_000
        while (!condition()) {
            assertTrue("waiting for: $what; ${app.downloads.batch.value}", System.currentTimeMillis() < end)
            Thread.sleep(200)
        }
    }

    @Test fun keepsSecretsWithTheKeystore() {
        val folder = rule.activity.noBackupFilesDir
        val file = SecretFile(File(folder, "test-secret"), "test")
        file.write("söme cookies")
        assertEquals("söme cookies", SecretFile(File(folder, "test-secret"), "test").read())
        file.write(null)
        assertNull(file.read())
        IdentityFile(File(folder, "test-identity")).loadOrCreate()
        val saved = File(folder, "test-identity").readBytes()
        IdentityFile(File(folder, "test-identity")).loadOrCreate()
        assertTrue("the same key is used again", saved.contentEquals(File(folder, "test-identity").readBytes()))
    }

    /** Without the Pixel Watch app on the phone, Play services answer that there is no Wear here. */
    @Test fun copesWithoutAWatch() = runBlocking {
        val line = PlayLine(rule.activity)
        println("TuneLink watch: this device is ${line.self()}, watches: ${line.nodes()}")
        assertEquals("watches", null, line.nodes())
        assertTrue("there is no such watch", !line.send("nobody", Paths.NOW, ByteArray(1)))
    }

    /** Many refusals at once crashed the app: microG changed its list while the main thread went through it. */
    @Test fun copesWithManyRefusals() = runBlocking {
        repeat(5) {
            val answers = List(20) { async(Dispatchers.Default) { PlayLine(rule.activity).nodes() } }.awaitAll()
            assertTrue("watches: $answers", answers.all { it == null })
        }
    }

    /** The way Play services ask since 2016. Without an answer they drop every message from the watch. */
    @Test fun answersPlayServices() {
        val answer = java.util.concurrent.CompletableFuture<Boolean>()
        val connection = object : android.content.ServiceConnection {
            override fun onServiceConnected(name: android.content.ComponentName, service: android.os.IBinder) { answer.complete(true) }
            override fun onNullBinding(name: android.content.ComponentName) { answer.complete(false) }
            override fun onServiceDisconnected(name: android.content.ComponentName) = Unit
        }
        val intent = android.content.Intent("com.google.android.gms.wearable.MESSAGE_RECEIVED", android.net.Uri.parse("wear://node/tunelink/hello"))
        application.bindService(intent.setPackage(application.packageName), connection, android.content.Context.BIND_AUTO_CREATE)
        try {
            assertTrue(answer.get(20, java.util.concurrent.TimeUnit.SECONDS))
        } finally {
            application.unbindService(connection)
        }
    }

    @Test fun aPictureThatFailedIsTriedAgain() {
        val file = File(rule.activity.cacheDir, "late.png").also { it.delete() }
        val activity = rule.activity
        val view = ComposeView(activity)
        rule.runOnUiThread {
            view.setContent {
                CompositionLocalProvider(LocalPlatform provides AndroidPlatform(activity)) { Picture("file://${file.path}", "x", Modifier.size(96.dp)) }
            }
            activity.addContentView(view, ViewGroup.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        }
        try {
            Thread.sleep(1_000) // it isn't there
            val red = Bitmap.createBitmap(64, 64, Bitmap.Config.ARGB_8888).apply { eraseColor(Color.RED) }
            file.outputStream().use { red.compress(Bitmap.CompressFormat.PNG, 90, it) }
            waitFor("the picture") {
                rule.mainClock.advanceTimeBy(500) // the test's clock runs the pause, and stands still during a screenshot
                val at = IntArray(2).also(view::getLocationOnScreen)
                val shot = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
                shot.copy(Bitmap.Config.ARGB_8888, false).getPixel(at[0] + view.width / 2, at[1] + view.height / 2) == Color.RED
            }
        } finally {
            rule.runOnUiThread { (view.parent as ViewGroup).removeView(view) }
        }
    }

    @Test fun makesCoversSmallForAWatch() = runBlocking {
        val file = File(rule.activity.cacheDir, "wide.png")
        val wide = Bitmap.createBitmap(1280, 720, Bitmap.Config.ARGB_8888)
        val random = java.util.Random(1) // noise is what a JPEG is worst at
        wide.setPixels(IntArray(1280 * 720) { random.nextInt() or (0xff shl 24) }, 0, 1280, 0, 0, 1280, 720)
        file.outputStream().use { wide.compress(Bitmap.CompressFormat.PNG, 100, it) }
        val small = SmallCovers(rule.activity).shrink("file://${file.path}")!!
        val shown = android.graphics.BitmapFactory.decodeByteArray(small, 0, small.size)
        assertEquals("320 x 320", "${shown.width} x ${shown.height}")
        assertTrue("${small.size} bytes", small.size <= tunelink.watch.Cover.MAX_BYTES)
        assertEquals("a picture that isn't there", null, SmallCovers(rule.activity).shrink("file:///nowhere.jpg"))
    }

    /** What a watch would send, given to the service's own desk. */
    @Test fun aWatchTurnsTheVolume() {
        addSongs()
        val before = PhoneLoudness(rule.activity).volume
        val other = if (before > 3) before - 2 else before + 2
        application.watch.heard("watch", Paths.DO, Press(Act.VOLUME, value = other.toLong()).toBytes())
        waitFor("the volume") { PhoneLoudness(rule.activity).volume == other }
        application.watch.heard("watch", Paths.DO, Press(Act.PLAY).toBytes())
        waitFor("music") { app.player.state.value.isPlaying }
        application.watch.heard("watch", Paths.DO, Press(Act.PAUSE).toBytes())
        waitFor("silence") { !app.player.state.value.isPlaying }
        val awake = WatchService.awake(rule.activity).apply { acquire(5_000) }
        assertTrue(awake.isHeld)
        awake.release()
    }

    @Test fun hasBluetoothOrSaysSo() {
        val adapter = rule.activity.getSystemService(BluetoothManager::class.java)?.adapter
        if (adapter == null) assertEquals(tunelink.devices.Radio.MISSING, app.devices.radio.value)
    }

    /** Android stops an app whose service isn't allowed its kind, and Bluetooth was never allowed here. */
    @Test fun aPcOnWifiNeedsNoBluetoothPermission() {
        LinkService.start(rule.activity)
        Thread.sleep(2_000)
        assertTrue(rule.activity.window.decorView.isAttachedToWindow)

        val here = NetworkInterface.getNetworkInterfaces().toList().filter { it.name.startsWith("wlan") }
            .flatMap { it.inetAddresses.toList() }.firstOrNull { it is Inet4Address && it.isSiteLocalAddress }
        assumeTrue("no Wi-Fi", here != null)
        val joined = CountDownLatch(1)
        val wifi = WifiSockets(rule.activity.application) { joined.countDown() }
        assertTrue(joined.await(10, TimeUnit.SECONDS))
        ServerSocket(0, 1, here).use { pc ->
            HomeNetwork(wifi::open).dial("${here!!.hostAddress}:${pc.localPort}").close()
            pc.accept().close()
        }
    }

    private fun writeTone(file: File, hertz: Double, seconds: Int, peak: Int = 8000) = RandomAccessFile(file, "rw").use { out ->
        val rate = 22_050
        val sound = ByteArray(rate * seconds * 2)
        for (i in 0 until rate * seconds) {
            val v = (sin(2 * PI * hertz * i / rate) * peak).toInt()
            sound[2 * i] = v.toByte()
            sound[2 * i + 1] = (v shr 8).toByte()
        }
        fun int(v: Int) = out.write(byteArrayOf(v.toByte(), (v shr 8).toByte(), (v shr 16).toByte(), (v shr 24).toByte()))
        fun short(v: Int) = out.write(byteArrayOf(v.toByte(), (v shr 8).toByte()))
        out.write("RIFF".toByteArray()); int(36 + sound.size); out.write("WAVEfmt ".toByteArray())
        int(16); short(1); short(1); int(rate); int(rate * 2); short(2); short(16)
        out.write("data".toByteArray()); int(sound.size); out.write(sound)
    }

    private companion object {
        val TITLES = listOf("Paper Lanterns", "Glass Orchard", "Copper Wires", "Tangerine Sky", "Saltwater Radio", "Slow Tide")

        /** In LUFS, by the PC's measure(). */
        val LEVELS = mapOf(
            "lossless.m4a" to -18.7, "tone.flac" to -18.7, "tone.m4a" to -18.4, "tone.mp3" to -19.2, "tone.ogg" to -18.7, "tone.opus" to -19.1, "tone.webm" to -19.1,
        )

        val SLOW_YTDLP = """
            import sys, time
            data = open("TONE", "rb").read()
            out = open(sys.argv[sys.argv.index("-o") + 1].replace("%(ext)s", "m4a"), "wb", buffering=0)
            first = len(data) // 5
            out.write(data[:first])
            print("TUNELINK", first, len(data), flush=True)
            time.sleep(12)
            out.write(data[first:])
            print("TUNELINK", len(data), len(data), flush=True)
        """.trimIndent()

        val LATE_YTDLP = """
            import sys, time
            print("[download] Sleeping 8.00 seconds as required by the site...", flush=True)
            time.sleep(8)
            data = open("TONE", "rb").read()
            open(sys.argv[sys.argv.index("-o") + 1].replace("%(ext)s", "m4a"), "wb").write(data)
            print("TUNELINK", len(data), len(data), flush=True)
        """.trimIndent()

        val FAKE_YTDLP = """
            import sys, time
            print("TUNELINK 5 10", flush=True)
            time.sleep(1)
            to = sys.argv[sys.argv.index("-o") + 1].replace("%(ext)s", "m4a")
            open(to, "wb").write(b"0123456789")
        """.trimIndent()
    }
}
