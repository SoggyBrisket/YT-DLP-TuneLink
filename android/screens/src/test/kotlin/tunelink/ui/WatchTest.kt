package tunelink.ui

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.toComposeImageBitmap
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.use
import com.sun.net.httpserver.HttpServer
import java.awt.Color
import java.awt.GradientPaint
import java.awt.image.BufferedImage
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.file.Path
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CopyOnWriteArrayList
import javax.imageio.ImageIO
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Runnable
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.KeyValues
import tunelink.PythonPeer
import tunelink.Settings
import tunelink.core.Lyrics
import tunelink.link.ByteStream
import tunelink.link.PairingCode
import tunelink.play.Place
import tunelink.play.Repeat
import tunelink.ui.watch.LYRICS
import tunelink.ui.watch.MORE
import tunelink.ui.watch.PAGES
import tunelink.ui.watch.PLAYER
import tunelink.ui.watch.WatchRoot
import tunelink.update.Installer
import tunelink.update.Releases
import tunelink.update.Step
import tunelink.update.Updates
import tunelink.update.WATCH_APP
import tunelink.watch.Act
import tunelink.watch.Cover
import tunelink.watch.Line
import tunelink.watch.Loudness
import tunelink.watch.Node
import tunelink.watch.Now
import tunelink.watch.Paths
import tunelink.watch.Player
import tunelink.watch.Press
import tunelink.watch.Reach
import tunelink.watch.SelfUpdate
import tunelink.watch.UpdateAsk
import tunelink.watch.WatchVersion
import tunelink.watch.Remote
import tunelink.watch.WatchDesk
import tunelink.watch.WatchView
import tunelink.watch.Words

/** The watch and the phone together, with the real app on the phone's side and only the radio pretended. */
@OptIn(ExperimentalFoundationApi::class)
class WatchTest {
    @TempDir lateinit var folder: Path
    private lateinit var stage: Stage
    private lateinit var desk: WatchDesk
    private lateinit var remote: Remote
    private lateinit var toPhone: Line
    private val said = CopyOnWriteArrayList<String>()
    @Volatile private var isNear = true
    @Volatile private var cover: ByteArray? = null
    @Volatile private var phoneAnswers = true
    @Volatile private var onWatch: SelfUpdate? = null

    /** The PC's real link code in a process of its own, once a test pairs with it. */
    private var pc: PythonPeer? = null
    @Volatile private var pcPort = 0
    @Volatile private var later = 0L

    /** The player is used from one thread, as on a phone. */
    private val main = Dispatchers.Default.limitedParallelism(1)

    private val loudness = object : Loudness {
        @Volatile override var volume = 9
        override val loudest = 15
    }

    @BeforeEach fun setUp() {
        stage = Stage(folder.toFile()) {
            val port = pcPort.takeIf { it > 0 } ?: throw IOException("it is off")
            val socket = Socket("127.0.0.1", port)
            ByteStream(socket.getInputStream(), socket.getOutputStream(), socket::close)
        }
        stage.addSongs(folder.toFile())
        val toWatch = object : Line {
            override suspend fun nodes() = if (isNear) listOf(Node("watch", "Pixel Watch 5")) else emptyList()
            override suspend fun send(node: String, path: String, data: ByteArray): Boolean {
                said += path
                if (isNear && path == Paths.UPDATE) {
                    val ask = UpdateAsk.from(data)!!
                    stage.scope.launch { onWatch?.run { if (ask.isGo) run() else tell("phone") } }
                } else if (isNear) remote.heard("phone", path, data)
                return isNear
            }
        }
        val toPhone = object : Line {
            override suspend fun nodes() = if (isNear) listOf(Node("phone", "Pixel")) else emptyList()
            override suspend fun send(node: String, path: String, data: ByteArray): Boolean {
                if (isNear && phoneAnswers) desk.heard("watch", path, data)
                return isNear
            }
        }
        desk = WatchDesk(stage.app, toWatch, loudness, { cover }, main) { System.nanoTime() / 1_000_000 + later }
        remote = Remote(stage.scope, toPhone)
        this.toPhone = toPhone
    }

    @AfterEach fun tearDown() {
        stage.close()
        pc?.close()
    }

    private fun waitFor(what: String, condition: () -> Boolean) {
        val end = System.nanoTime() + 10_000_000_000
        while (!condition()) {
            check(System.nanoTime() < end) { "waited for $what: ${remote.state.value}" }
            Thread.sleep(10)
        }
    }

    private val now get() = remote.state.value.now
    private val playing get() = stage.player.state.value

    private fun play(index: Int = 0) {
        stage.player.play(SONGS, index, Place.LIBRARY)
        remote.open()
        waitFor("the song") { now?.song?.id == SONGS[index].id }
    }

    @Test fun `shows what the phone plays, and every button works`() {
        play(1)
        assertEquals(30, now!!.song!!.score)
        assertEquals("Mira Vale", now!!.song!!.artist)
        assertEquals("Copper Wires", now!!.next)
        remote.toggle()
        assertFalse(now!!.isPlaying) // at once
        waitFor("silence") { !playing.isPlaying }
        remote.toggle()
        waitFor("music") { playing.isPlaying }
        remote.like()
        waitFor("+40") { now!!.song!!.score == 40 }
        remote.dislike()
        waitFor("+30") { now!!.song!!.score == 30 }
        remote.nextRepeat()
        waitFor("repeat") { playing.repeat == Repeat.ALL && now!!.repeat == Repeat.ALL }
        remote.toggleSmart()
        waitFor("smart shuffle") { playing.isSmart && now!!.isSmart }
        remote.next()
        waitFor("the next song") { playing.index == 2 && now!!.song!!.id == SONGS[2].id }
        remote.previous()
        waitFor("the song before") { now!!.song!!.id == SONGS[1].id }
        remote.seekTo(60_000)
        waitFor("the place") { stage.player.positionMs == 60_000L }
        assertTrue(remote.positionMs() in 60_000..65_000)
    }

    private fun say(words: String): String {
        remote.forgetAnswer()
        remote.say(words)
        waitFor("an answer to: $words") { remote.answered.value != null }
        return remote.answered.value!!.text
    }

    @Test fun `does what is said to the watch`() {
        play(1)
        assertEquals("Paused", say("Pause."))
        waitFor("silence") { !playing.isPlaying }
        assertEquals("Playing", say("resume"))
        waitFor("music") { playing.isPlaying }
        assertEquals("Liked Glass Orchard", say("like this song on TuneLink"))
        waitFor("+40") { stage.app.library.view.value.score(SONGS[1].id) == 40 }
        assertEquals("Next song", say("skip"))
        waitFor("the next song") { playing.index == 2 }
        assertEquals("Quieter", say("volume down"))
        waitFor("the volume") { loudness.volume == 6 }
        assertEquals("Repeating the queue", say("repeat all"))
        waitFor("repeat") { playing.repeat == Repeat.ALL }
        assertEquals("Playing Saltwater Radio by Oku", say("Play saltwater radio by Oku"))
        waitFor("the song") { playing.track?.id == SONGS[5].id }
        assertEquals("Playing The Night Buses", say("play songs by the night buses"))
        waitFor("the artist") { playing.track?.id == SONGS[2].id }
        assertEquals("Playing the playlist Late night drive", say("play my late night playlist"))
        waitFor("the playlist") { playing.place.name == "Late night drive" }
        assertEquals("There is no playlist called “polka”.", say("play the polka playlist"))
        assertTrue(say("make me a sandwich").startsWith("I didn't get"))
    }

    @Test fun `says so if the phone doesn't answer what is said`() {
        play()
        phoneAnswers = false
        remote.say("next")
        val end = System.nanoTime() + 25_000_000_000
        while (remote.answered.value == null) {
            check(System.nanoTime() < end)
            Thread.sleep(50)
        }
        assertEquals("No answer. Is TuneLink on the phone up to date?", remote.answered.value!!.text)
    }

    @Test fun `the crown changes the phone's volume, and stops at its ends`() {
        play()
        assertEquals(9, now!!.volume)
        repeat(3) { assertTrue(remote.turn(1)) }
        assertEquals(12, now!!.volume)
        waitFor("the volume") { loudness.volume == 12 }
        assertTrue(remote.turn(99))
        waitFor("the loudest") { loudness.volume == 15 }
        assertFalse(remote.turn(1))
        loudness.volume = 4 // the buttons on the phone
        waitFor("the phone's own change") { now!!.volume == 4 }
    }

    @Test fun `a late press counts for the song that was shown`() {
        play()
        desk.heard("watch", Paths.DO, Press(Act.SEEK, "another", 5_000).toBytes())
        desk.heard("watch", Paths.DO, Press(Act.LIKE, SONGS[3].id).toBytes())
        waitFor("its score") { stage.app.library.view.value.score(SONGS[3].id) == 10 }
        assertEquals(0, stage.player.positionMs)
        assertEquals(0, stage.app.library.view.value.score(SONGS[0].id))
    }

    @Test fun `gets the lyrics of each song, and new ones when they are found`() {
        stage.store.setLyrics(SONGS[0].id, Lyrics(WORDS, true, "Ann"))
        play()
        waitFor("the lyrics") { remote.state.value.words?.lyrics?.timed == true }
        remote.next()
        waitFor("the next song") { now!!.song!!.id == SONGS[1].id }
        assertNull(now!!.song!!.words)
        assertNull(remote.state.value.words)
        stage.store.setLyrics(SONGS[1].id, Lyrics("Plain words"))
        runBlocking { stage.app.extras.refresh() }
        waitFor("the new lyrics") { remote.state.value.words?.lyrics?.text == "Plain words" }
    }

    @Test fun `gets each cover once, and does without one that the phone can't get`() {
        cover = byteArrayOf(1, 2, 3)
        play()
        waitFor("the cover") { remote.state.value.cover.contentEquals(cover) }
        remote.next()
        waitFor("the next cover") { now!!.song!!.id == SONGS[1].id && remote.state.value.cover != null }
        remote.previous()
        waitFor("the first song") { now!!.song!!.id == SONGS[0].id }
        assertTrue(remote.state.value.cover != null) // at once
        remote.close()
        remote.open()
        Thread.sleep(700)
        assertEquals(2, said.count { it == Paths.COVER })
        cover = null
        remote.next(); remote.next()
        waitFor("the answer") { now!!.song!!.id == SONGS[2].id && said.count { it == Paths.COVER } == 3 }
        Thread.sleep(700)
        assertNull(remote.state.value.cover)
        assertEquals(3, said.count { it == Paths.COVER })
        cover = ByteArray(Cover.MAX_BYTES + 1)
        assertNull(Cover.from(Cover(5, cover!!).toBytes()))
        assertEquals(Cover.MAX_BYTES, Cover.from(Cover(-5, ByteArray(Cover.MAX_BYTES)).toBytes())!!.jpeg.size)
        for (bad in listOf("", "\n", "x\nabc", "12")) assertNull(Cover.from(bad.toByteArray()))
    }

    @Test fun `the phone is quiet while nothing changes, and after the watch closes`() {
        play()
        stage.player.toggle()
        waitFor("silence") { !now!!.isPlaying }
        Thread.sleep(700)
        val before = said.size
        Thread.sleep(1_500)
        assertEquals(before, said.size)
        remote.close()
        Thread.sleep(700)
        stage.player.toggle()
        Thread.sleep(1_200)
        assertEquals(before, said.size)
        remote.open()
        waitFor("what it missed") { now!!.isPlaying }
    }

    @Test fun `says what is missing, and goes on by itself`() {
        isNear = false
        remote.open()
        waitFor("no phone") { remote.state.value.reach == Reach.NO_PHONE }
        phoneAnswers = false
        isNear = true
        waitFor("no answer") { remote.state.value.reach == Reach.NO_ANSWER }
        phoneAnswers = true
        waitFor("the phone") { remote.state.value.reach == Reach.CONNECTED }
        assertNull(now!!.song)
        remote.toggle()
        waitFor("smart shuffle") { playing.isSmart }
    }

    @Test fun `the phone says what it knows of the watch`() = runBlocking {
        suspend fun state() = desk.look()!!.single().state
        assertEquals(WatchView("watch", "Pixel Watch 5", WatchView.State.SILENT), desk.look()!!.single())
        play()
        assertEquals(WatchView.State.OPEN, state())
        remote.close()
        val end = System.nanoTime() + 5_000_000_000
        while (state() != WatchView.State.CLOSED) check(System.nanoTime() < end)
        isNear = false
        assertEquals(emptyList<WatchView>(), desk.look())
    }

    /** GitHub with one release of the watch app, on this computer. */
    private fun watchUpdates(app: ByteArray, installer: Installer): Pair<HttpServer, Updates> {
        val list = """[{"tag_name": "v9.0.0", "draft": false, "prerelease": false, "assets": [
            {"name": "TuneLink-watch-9.0.0.apk", "state": "uploaded", "size": ${app.size}}]}]"""
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0).apply {
            createContext("/") { exchange ->
                val body = if (exchange.requestURI.path == "/list") list.toByteArray() else app
                exchange.sendResponseHeaders(200, body.size.toLong())
                exchange.responseBody.use { it.write(body) }
            }
            start()
        }
        val address = "http://127.0.0.1:${server.address.port}"
        val releases = Releases("$address/list", address, WATCH_APP)
        val settings = Settings(object : KeyValues {
            val values = java.util.concurrent.ConcurrentHashMap<String, String>()
            override fun get(key: String) = values[key]
            override fun set(key: String, value: String?) { if (value == null) values.remove(key) else values[key] = value }
        })
        return server to Updates(stage.scope, settings, "0.5.0", releases, installer, folder.resolve("watch").toFile())
    }

    @Test fun `the phone has the watch update itself, and hears how far it is`() = runBlocking {
        val installed = CopyOnWriteArrayList<ByteArray>()
        val installer = object : Installer {
            override var isAllowed = false
            override fun askToAllow() = Unit
            override fun install(file: File, onEnd: (String?) -> Unit) { installed += file.readBytes() }
        }
        val app = ByteArray(300_000) { it.toByte() }
        val (server, updates) = watchUpdates(app, installer)
        suspend fun version() = desk.look()!!.single().version
        suspend fun waitForVersion(what: String, condition: (WatchVersion?) -> Boolean) {
            val end = System.nanoTime() + 10_000_000_000
            while (!condition(version())) {
                check(System.nanoTime() < end) { "waited for $what: ${version()}" }
                delay(20)
            }
        }
        try {
            assertNull(version()) // an older watch app says nothing
            delay(200)
            assertNull(version())
            later += 61_000
            onWatch = SelfUpdate(toPhone, "0.5.0") { updates }
            waitForVersion("the version") { it == WatchVersion("0.5.0") }
            assertEquals(WatchView.State.CLOSED, desk.look()!!.single().state)

            desk.update("watch")
            assertEquals(Step.CHECKING, version()!!.step) // at once
            waitForVersion("the reason") { it!!.step == Step.NONE && it.problem == Updates.NOT_ALLOWED && it.newer == "9.0.0" }
            assertTrue(installed.isEmpty())

            installer.isAllowed = true
            desk.update("watch")
            waitForVersion("the installing") { it!!.step == Step.INSTALLING && it.total == app.size.toLong() }
            assertTrue(app.contentEquals(installed.single()))

            onWatch = SelfUpdate(toPhone, "9.0.0") { null } // what Android starts after it
            onWatch!!.tell()
            assertEquals(WatchVersion("9.0.0"), version())

            isNear = false
            desk.update("watch")
            delay(200)
            isNear = true
            waitForVersion("the problem") { it!!.problem != null && it.step == Step.NONE }
            onWatch = null
            desk.update("watch")
            later += 121_000
            assertNull(version()) // a watch that went silent in the middle
        } finally {
            server.stop(0)
        }
    }

    @Test fun `survives nonsense`() {
        play()
        for (bad in listOf("", "[]", "{", "{\"act\":\"explode\"}", "{\"song\":7}", "{\"song\":{}}")) {
            desk.heard("watch", Paths.DO, bad.toByteArray())
            remote.heard("phone", Paths.LYRICS, bad.toByteArray())
        }
        assertNull(Now.from("{\"song\":{}}".toByteArray()))
        assertNull(Words.from("{\"song\":\"a\",\"text\":\"\\u0007\"}".toByteArray())!!.lyrics)
        remote.heard("stranger", Paths.NOW, Now(volume = 1).toBytes())
        assertEquals(SONGS[0].id, now!!.song!!.id)
        for (n in listOf(Now(), now!!)) assertEquals(n, Now.from(n.toBytes()))
        assertEquals(0, Now.from("{\"volume\":-5,\"loudest\":0}".toByteArray())!!.volume)
    }

    // --- a linked PC ----------------------------------------------------------------------------------

    private val episode = mapOf("id" to "episode:aaaaaaaaaaa", "title" to "PKA 836 W/ Somebody", "artist" to "WoodysGamertag", "score" to 0)
    private val pcSong = mapOf("id" to "yt:pcsong00001", "title" to "Desk Song", "artist" to "The Monitors", "score" to 40, "words" to 5)

    private fun pcPlays(song: Map<String, Any?>?, vararg more: Pair<String, Any?>) {
        val now = mapOf("song" to song, "playing" to true, "position" to 1000, "duration" to 200_000, "volume" to 16, "loudest" to 20, "ago" to 0)
        pc!!.call("app_plays", "now" to now + more)
    }

    private fun pair() = runBlocking {
        val peer = PythonPeer().also { pc = it }
        pcPort = ((peer.call("start_app", "root" to folder.toString()) as Map<*, *>)["port"] as Long).toInt()
        val code = PairingCode.parse(peer.call("app_offer") as String)
        stage.app.devices.pair(code, code.bluetoothAddress!!)
        waitFor("the PC") { stage.app.devices.connected().isNotEmpty() }
    }

    private fun told() = (pc!!.call("app_remote") as List<*>).map { it as Map<*, *> }

    @Test fun `playing on the PC hands the watch to it, and the watch pauses it`() {
        play()
        pair()
        pcPlays(pcSong)
        waitFor("the PC's song") { now?.song?.title == "Desk Song" }
        assertEquals("Office PC", now!!.player!!.name)
        assertEquals(listOf(Player.PHONE), now!!.others.map { it.id })
        assertTrue(now!!.isPlaying)
        remote.toggle()
        waitFor("the pause on the PC") { told().any { it["act"] == "pause" } }
        assertTrue(playing.isPlaying) // the phone isn't touched
        pcPlays(pcSong, "playing" to false)
        Thread.sleep(1_300) // the watch's own word on it holds for so long
        waitFor("silence") { !now!!.isPlaying }
        assertTrue(remote.turn(2))
        remote.like()
        remote.seekTo(90_000)
        waitFor("the other buttons") { told().size >= 4 }
        assertEquals(setOf("pause", "volume", "like", "seek"), told().map { it["act"] }.toSet())
        assertEquals(18L, told().find { it["act"] == "volume" }!!["value"])
        assertEquals("yt:pcsong00001", told().find { it["act"] == "like" }!!["song"])
        assertEquals(9, loudness.volume)
        remote.close()
        waitFor("the end") { told().last()["t"] == "remote.off" }
    }

    @Test fun `what is said right after opening goes to the PC that plays`() {
        pair()
        pcPlays(pcSong)
        remote.open() // as the assistant does it: nothing is known yet
        assertEquals("Paused", say("pause"))
        waitFor("the pause on the PC") { told().any { it["act"] == "pause" } }
        assertEquals("Songs can only be picked on the phone. Choose Phone on the watch first.", say("play saltwater radio"))
    }

    @Test fun `the watch goes to what started last, or was chosen since`() {
        pair()
        pcPlays(pcSong, "ago" to 5_000)
        remote.open()
        waitFor("the PC, as nothing played on the phone") { now?.player?.name == "Office PC" }
        stage.player.play(SONGS, 0, Place.LIBRARY)
        waitFor("the phone") { now!!.player!!.isPhone && now!!.song!!.id == SONGS[0].id }
        stage.player.next() // the next song is no new start
        pcPlays(pcSong, "ago" to 0)
        waitFor("the PC again") { now!!.player!!.name == "Office PC" }
        stage.player.next()
        Thread.sleep(700)
        assertEquals("Office PC", now!!.player!!.name)
        remote.control(now!!.others.single())
        waitFor("the choice") { now!!.player!!.isPhone }
        remote.toggle()
        waitFor("the pause on the phone") { !playing.isPlaying }
        assertTrue(told().none { it["t"] == "remote.do" })
        // A press that was meant for the PC still goes there.
        val id = now!!.others.single().id
        desk.heard("watch", Paths.DO, Press(Act.PAUSE, player = id).toBytes())
        waitFor("the late press") { told().any { it["act"] == "pause" } }
        assertFalse(playing.isPlaying)
    }

    @Test fun `says so when the PC is gone, and goes on when it is back`() {
        pair()
        pcPlays(pcSong)
        remote.open()
        waitFor("the PC") { now?.song?.title == "Desk Song" }
        val port = pcPort
        pcPort = 0
        pc!!.call("app_hang_up")
        waitFor("the word that it's gone") { now!!.isGone }
        assertNull(now!!.song)
        scene(PLAYER).use { it.settle("pc-gone") }
        pcPort = port
        stage.app.devices.connectNow()
        waitFor("the PC again") { !now!!.isGone && now!!.song?.title == "Desk Song" }

        pc!!.call("app_plays", "now" to null) // connected, but it doesn't answer
        remote.toggle()
        later += 4_500
        waitFor("no answer") { now!!.isGone }
        stage.player.play(SONGS, 0, Place.LIBRARY)
        waitFor("the phone, which plays") { now!!.song?.id == SONGS[0].id && !now!!.isGone }
    }

    @Test fun `shows the PC's lyrics, and episodes with what fits them`() {
        pair()
        pc!!.call("app_lyrics", "track_id" to "yt:pcsong00001", "text" to "Words from the PC")
        pcPlays(pcSong)
        remote.open()
        waitFor("the lyrics") { remote.state.value.words?.lyrics?.text == "Words from the PC" }
        scene(PLAYER).use { it.settle("pc-song") }
        scene(MORE).use { it.settle("pc-more") }
        pcPlays(episode, "kind" to "episode")
        waitFor("the episode") { now!!.isEpisode }
        scene(PLAYER).use {
            it.settle("pc-episode")
            it.press(182f, 106f)
            waitFor("the skip") { told().any { m -> m["act"] == "next" } }
        }
        scene(MORE).use { it.settle("pc-episode-more") }
    }

    @Test fun `an older PC app changes nothing`() {
        play()
        pair()
        waitFor("a question") { (pc!!.call("app_asked") as Long) > 0 }
        Thread.sleep(600)
        assertNull(now!!.player)
        assertEquals(SONGS[0].id, now!!.song!!.id)
    }

    // --- pictures ------------------------------------------------------------------------------------

    private val screenThread = object : CoroutineDispatcher() {
        private val waiting = ConcurrentLinkedQueue<Runnable>()
        override fun dispatch(context: CoroutineContext, block: Runnable) { waiting += block }
        fun run() { while (true) (waiting.poll() ?: return).run() }
    }
    private var time = 0L

    /** Lets it work for so long, and takes a picture. */
    private fun ImageComposeScene.settle(name: String? = null, millis: Int = 480) {
        repeat(millis / 40) {
            Thread.sleep(40)
            screenThread.run()
            time += 40_000_000
            render(time)
        }
        if (name == null) return
        val out = File(System.getProperty("pictures")).apply { mkdirs() }
        render(time).encodeToData()!!.bytes.let { out.resolve("watch-$name.png").writeBytes(it) }
    }

    private fun ImageComposeScene.press(x: Float, y: Float) {
        val scale = size / 228f
        for (type in listOf(PointerEventType.Press, PointerEventType.Release)) {
            sendPointerEvent(type, Offset(x * scale, y * scale), timeMillis = time / 1_000_000)
            settle(millis = 40)
        }
    }

    private var size = 456

    private fun scene(page: Int, turned: Int = 0) =
        ImageComposeScene(size, size, Density(2f), screenThread) {
            WatchRoot(remote, null, "0.7.0", rememberPagerState(page) { PAGES }, IntSize(size, size), turned) { jpeg ->
                org.jetbrains.skia.Image.makeFromEncoded(jpeg).toComposeImageBitmap()
            }
        }

    @Test fun `draws every page, on both sizes`() {
        stage.store.setLyrics(SONGS[1].id, Lyrics(WORDS, true, "Ann"))
        play(1)
        stage.player.positionMs = 21_000
        waitFor("the lyrics") { remote.state.value.words != null && remote.positionMs() > 20_000 }
        for (s in listOf(456, 408)) {
            size = s
            scene(PLAYER).use { it.settle("player-$s") }
            scene(PLAYER, turned = 1).use { it.settle("volume-$s") }
            scene(LYRICS).use { it.settle("lyrics-$s", 1_600) }
            scene(MORE).use { it.settle("more-$s") }
        }
        size = 456
        scene(PLAYER).use {
            it.settle()
            it.press(167f, 166f)
            waitFor("the like") { now!!.song!!.score == 40 }
            it.press(114f, 106f)
            waitFor("the pause") { !playing.isPlaying }
        }
        remote.next(); remote.next(); remote.next()
        waitFor("the long title") { now!!.song!!.id == SONGS[4].id }
        scene(PLAYER).use { it.settle("long") }
        isNear = false
        remote.close()
        remote.open()
        waitFor("no phone") { remote.state.value.reach == Reach.NO_PHONE }
        scene(PLAYER).use { it.settle("no-phone") }
    }

    private fun jpeg(draw: java.awt.Graphics2D.() -> Unit): ByteArray {
        val image = BufferedImage(320, 320, BufferedImage.TYPE_INT_RGB)
        image.createGraphics().apply(draw).dispose()
        return ByteArrayOutputStream().also { ImageIO.write(image, "jpg", it) }.toByteArray()
    }

    @Test fun `text stays readable on any cover`() {
        val sunset: java.awt.Graphics2D.() -> Unit = {
            paint = GradientPaint(0f, 0f, Color(0xF2A65A), 0f, 320f, Color(0x3B1F5B))
            fillRect(0, 0, 320, 320)
            color = Color(0xFFE9A8); fillOval(110, 60, 100, 100)
            color = Color(0x20143A); fillPolygon(intArrayOf(0, 90, 170, 250, 320, 320, 0), intArrayOf(230, 150, 220, 160, 230, 320, 320), 7)
        }
        stage.store.setLyrics(SONGS[1].id, Lyrics(WORDS, true, "Ann"))
        for ((name, draw) in listOf<Pair<String, java.awt.Graphics2D.() -> Unit>>("white" to { color = Color.WHITE; fillRect(0, 0, 320, 320) }, "sunset" to sunset)) {
            cover = jpeg(draw)
            play(if (name == "white") 0 else 1)
            stage.player.positionMs = 21_000
            waitFor("the cover") { remote.state.value.cover.contentEquals(cover) && (name == "white" || remote.state.value.words != null) }
            for ((page, most) in listOf(PLAYER to 0.39, LYRICS to 0.18, MORE to 0.18)) scene(page).use { scene ->
                scene.settle("cover-$name-$page", 1_600)
                val picture = ImageIO.read(File(System.getProperty("pictures"), "watch-cover-$name-$page.png"))
                fun lightness(x: Int, y: Int) = Color(picture.getRGB(x, y)).let { (0.21 * it.red + 0.72 * it.green + 0.07 * it.blue) / 255 }
                assertTrue(lightness(30, 190) <= most, "$name $page: ${lightness(30, 190)}") // between the ring and what the page shows
                assertTrue(lightness(228, 410) <= 0.23, "$name $page: ${lightness(228, 410)} under the score")
                if (name == "white") assertTrue(lightness(30, 190) > most - 0.05, "$page: ${lightness(30, 190)}, where is the cover?")
            }
        }
    }

    private companion object {
        const val WORDS = "[00:05.00]We left the harbour late\n[00:10.00]with paper in our hands\n" +
            "[00:15.00]and every light we lit\n[00:20.00]was floating out to land\n[00:28.00]\n[00:35.00]Oh, carry me home\n" +
            "[00:40.00]carry me over the water"
    }
}
