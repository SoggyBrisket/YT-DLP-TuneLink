package tunelink.ui

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.use
import java.io.File
import java.io.IOException
import java.net.Socket
import java.nio.file.Path
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.PythonPeer
import tunelink.headset.Ears
import tunelink.headset.EarsState
import tunelink.headset.Headset
import tunelink.headset.HeadsetDesk
import tunelink.headset.WatchEars
import tunelink.link.ByteStream
import tunelink.link.PairingCode
import tunelink.ui.watch.MORE
import tunelink.ui.watch.PAGES
import tunelink.ui.watch.WatchRoot
import tunelink.watch.Line
import tunelink.watch.Loudness
import tunelink.watch.Node
import tunelink.watch.Paths
import tunelink.watch.Remote
import tunelink.watch.WatchDesk

private const val KZ = "0C:DD:24:11:22:33"

/** The phone, the watch and the PC's real link code hand over one pretended headset, which stays with whoever has it. */
@OptIn(ExperimentalFoundationApi::class)
class HeadsetTest {
    @TempDir lateinit var folder: Path
    private lateinit var stage: Stage
    private lateinit var desk: HeadsetDesk
    private lateinit var onWatch: WatchEars
    private lateinit var remote: Remote
    private var pc: PythonPeer? = null
    @Volatile private var pcPort = 0
    @Volatile private var isWatchNear = true

    private inner class Pretended(isOn: Boolean, private val other: () -> Pretended) : Ears {
        override val state = MutableStateFlow(EarsState(listOf(Headset(KZ, "KZ AZ09 Pro", isOn))))
        @Volatile var works = true
        val isOn get() = state.value.headsets.any { it.isOn }
        override fun refresh() = Unit
        override fun connect(id: String) { if (works && !other().isOn) set(true) }
        override fun disconnect(id: String) = set(false)
        fun set(on: Boolean) = state.update { s -> s.copy(headsets = s.headsets.map { it.copy(isOn = on) }) }
    }

    private val phone: Pretended by lazy { Pretended(true) { watch } }
    private val watch: Pretended by lazy { Pretended(false) { phone } }

    @BeforeEach fun setUp() {
        stage = Stage(folder.toFile()) {
            val socket = Socket("127.0.0.1", pcPort.takeIf { it > 0 } ?: throw IOException("it is off"))
            ByteStream(socket.getInputStream(), socket.getOutputStream(), socket::close)
        }
        val toWatch = object : Line {
            override suspend fun nodes() = if (isWatchNear) listOf(Node("w", "Pixel Watch 5")) else emptyList()
            override suspend fun send(node: String, path: String, data: ByteArray): Boolean {
                if (isWatchNear) if (path == Paths.HEADSET) onWatch.heard("phone", data) else remote.heard("phone", path, data)
                return isWatchNear
            }
        }
        val loudness = object : Loudness {
            override var volume = 1
            override val loudest = 1
        }
        val watchDesk = WatchDesk(stage.app, toWatch, loudness, { null }, kotlinx.coroutines.Dispatchers.Default)
        val toPhone = object : Line {
            override suspend fun nodes() = listOf(Node("phone", "Pixel"))
            override suspend fun send(node: String, path: String, data: ByteArray): Boolean {
                if (path == Paths.HEADSET) desk.heardWatch("w", data) else watchDesk.heard("w", path, data)
                return true
            }
        }
        remote = Remote(stage.scope, toPhone)
        onWatch = WatchEars(stage.scope, toPhone, watch)
        desk = HeadsetDesk(stage.scope, stage.app.settings, phone, stage.app.devices, toWatch, HeadsetDesk.Patience(600, 600, 1_000, 50))
        stage.app.headset = desk
        desk.start()
    }

    @AfterEach fun tearDown() {
        stage.close()
        pc?.close()
    }

    private fun waitFor(what: String, condition: () -> Boolean) {
        val end = System.nanoTime() + 10_000_000_000
        while (!condition()) {
            check(System.nanoTime() < end) { "waited for $what: ${desk.view.value}" }
            Thread.sleep(10)
        }
    }

    private val spots get() = desk.view.value.spots
    private val on get() = spots.filter { it.isOn }.map { it.id }

    private fun switchOn() {
        stage.app.settings.headset.set(true)
        onWatch.open()
        waitFor("the watch") { spots.any { it.id == "w" } && onWatch.view.value != null }
    }

    /** Moves it, and waits until everybody can know where it is and what went wrong. */
    private fun move(to: String, endsAt: String = to, problem: String? = null) {
        runBlocking { desk.move(KZ, to)!!.join() }
        waitFor("$endsAt and $problem") { desk.view.value.run { moving == null && this.problem == problem } && on == listOf(endsAt) }
    }

    private fun pair(isOn: Boolean): String = runBlocking {
        val peer = PythonPeer().also { pc = it }
        pcPort = ((peer.call("start_app", "root" to folder.toString()) as Map<*, *>)["port"] as Long).toInt()
        val code = PairingCode.parse(peer.call("app_offer") as String)
        stage.app.devices.pair(code, code.bluetoothAddress!!)
        waitFor("the link") { stage.app.devices.connected().isNotEmpty() }
        peer.call("app_headset", "id" to KZ, "on" to isOn)
        waitFor("the PC's plugin") { spots.any { it.name == "Office PC" } }
        spots.first { it.name == "Office PC" }.id
    }

    private fun told() = (pc!!.call("app_headset_told") as List<*>).map { it as Map<*, *> }.filter { it["kind"] == "do" }.map { it["on"] }

    @Test fun `off, nothing is asked or answered`() {
        onWatch.open()
        desk.move(KZ, "w")
        Thread.sleep(300)
        assertTrue(phone.isOn)
        assertNull(onWatch.view.value)
        assertEquals(1, spots.size)
    }

    @Test fun `goes to the watch and back, from either`() {
        switchOn()
        assertEquals(listOf("phone"), on)
        onWatch.move("w")
        waitFor("the watch has it") { on == listOf("w") && desk.view.value.moving == null }
        assertFalse(phone.isOn)
        waitFor("the watch says so") { onWatch.view.value!!.spots.single { it.isOn }.id == "w" }
        move("phone")
        stage.app.settings.headset.set(false)
        waitFor("the watch shows nothing") { onWatch.view.value == null }
    }

    @Test fun `goes to the PC and back, and the PC can ask for it`() {
        switchOn()
        val id = pair(isOn = false)
        move(id)
        assertFalse(phone.isOn)
        move("w")
        assertEquals(listOf(true, false), told())
        pc!!.call("app_headset_move", "id" to KZ, "to" to id)
        waitFor("the PC has it") { on == listOf(id) && desk.view.value.moving == null }
    }

    @Test fun `one that fails gives it back, and one that is gone takes nothing`() {
        switchOn()
        watch.works = false
        move("w", "phone", "It is back on the phone. Pixel Watch 5 couldn't connect to the headset. Is it switched on and close by?")
        assertTrue(phone.isOn)
        isWatchNear = false
        move("w", "phone", "That device can't be reached now.")
        assertTrue(phone.isOn)
    }

    @Test fun `draws the phone's panel and the watch's page`() {
        stage.addSongs(folder.toFile())
        switchOn()
        pair(isOn = false)
        remote.open()
        waitFor("the remote") { remote.state.value.now != null }
        val out = File(System.getProperty("pictures")).apply { mkdirs() }
        fun ImageComposeScene.save(name: String) {
            var time = 0L
            repeat(12) { render(time); time += 100_000_000; Thread.sleep(30) }
            out.resolve("headset-$name.png").writeBytes(render(time).encodeToData()!!.bytes)
        }
        val nav = Nav().apply { open(Route.Devices) }
        ImageComposeScene(822, 2400, Density(2f)) { Root(stage.app, stage.platform, nav) }.use { it.save("phone") }
        ImageComposeScene(456, 456, Density(2f)) {
            WatchRoot(remote, null, "0.15.0", rememberPagerState(MORE) { PAGES }, IntSize(456, 456), 0, onWatch) { null }
        }.use { it.save("watch") }
    }
}
