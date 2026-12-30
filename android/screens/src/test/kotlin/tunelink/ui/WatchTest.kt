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
import java.awt.Color
import java.awt.GradientPaint
import java.awt.image.BufferedImage
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.file.Path
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CopyOnWriteArrayList
import javax.imageio.ImageIO
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Runnable
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.core.Lyrics
import tunelink.play.Place
import tunelink.play.Repeat
import tunelink.ui.watch.LYRICS
import tunelink.ui.watch.MORE
import tunelink.ui.watch.PAGES
import tunelink.ui.watch.PLAYER
import tunelink.ui.watch.WatchRoot
import tunelink.watch.Act
import tunelink.watch.Cover
import tunelink.watch.Line
import tunelink.watch.Loudness
import tunelink.watch.Node
import tunelink.watch.Now
import tunelink.watch.Paths
import tunelink.watch.Press
import tunelink.watch.Reach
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
    private val said = CopyOnWriteArrayList<String>()
    @Volatile private var isNear = true
    @Volatile private var cover: ByteArray? = null
    @Volatile private var phoneAnswers = true

    /** The player is used from one thread, as on a phone. */
    private val main = Dispatchers.Default.limitedParallelism(1)

    private val loudness = object : Loudness {
        @Volatile override var volume = 9
        override val loudest = 15
    }

    @BeforeEach fun setUp() {
        stage = Stage(folder.toFile())
        stage.addSongs(folder.toFile())
        val toWatch = object : Line {
            override suspend fun nodes() = if (isNear) listOf(Node("watch", "Pixel Watch 5")) else emptyList()
            override suspend fun send(node: String, path: String, data: ByteArray): Boolean {
                said += path
                if (isNear) remote.heard("phone", path, data)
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
        desk = WatchDesk(stage.app, toWatch, loudness, { cover }, main)
        remote = Remote(stage.scope, toPhone)
    }

    @AfterEach fun tearDown() = stage.close()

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
        assertEquals(WatchView("Pixel Watch 5", WatchView.State.SILENT), desk.look()!!.single())
        play()
        assertEquals(WatchView.State.OPEN, state())
        remote.close()
        val end = System.nanoTime() + 5_000_000_000
        while (state() != WatchView.State.CLOSED) check(System.nanoTime() < end)
        isNear = false
        assertEquals(emptyList<WatchView>(), desk.look())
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
            WatchRoot(remote, null, "0.6.3", rememberPagerState(page) { PAGES }, IntSize(size, size), turned) { jpeg ->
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
