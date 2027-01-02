package tunelink.link

import java.io.File
import java.io.OutputStream
import java.net.ServerSocket
import java.net.Socket
import java.util.Random
import java.util.concurrent.CompletableFuture
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import javax.crypto.KeyGenerator
import kotlin.concurrent.thread
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.PythonPeer
import tunelink.TestDatabase
import tunelink.core.AudioFile
import tunelink.core.AudioFolder
import tunelink.core.LargeRemoval
import tunelink.core.Lyrics
import tunelink.core.Peer
import tunelink.core.Store
import tunelink.core.asObject
import tunelink.song
import tunelink.waitFor

/** This phone code against the PC's real code, over a local socket instead of Bluetooth. */
class LinkTest {
    @TempDir lateinit var folder: File
    private val python = PythonPeer()
    private lateinit var pc: Map<String, Any?>
    private val store = Store(TestDatabase())
    private val audio by lazy { AudioFolder(File(folder, "phone-audio"), store) }
    private val identity = Identity.generate()
    private val opened = ArrayList<LinkSession>()

    @BeforeEach
    fun start() {
        pc = python.call("start_pc", "root" to folder.path).asObject()!!
    }

    @AfterEach
    fun stop() {
        opened.forEach { it.close() }
        python.close()
    }

    private fun connector(me: Identity = identity) = LinkConnector(me, store, audio, "My phöne")

    private fun stream(slowly: Boolean = false): ByteStream {
        val socket = Socket("127.0.0.1", (pc["port"] as Long).toInt()).apply { tcpNoDelay = true }
        val out = socket.getOutputStream()
        val slow = object : OutputStream() {
            override fun write(b: Int) = out.write(b)
            override fun write(b: ByteArray) {
                out.write(b)
                if (b.size > 10_000) Thread.sleep(5)
            }
        }
        return ByteStream(socket.getInputStream(), if (slowly) slow else out, socket::close)
    }

    private fun code() = PairingCode.parse(python.call("offer") as String)

    private fun pair(slowly: Boolean = false): LinkSession = connector().pair(stream(slowly), code()).also(::use)

    private fun reconnect() = connector().reconnect(stream(), store.peers().single()).also(::use)

    private fun use(session: LinkSession) {
        assertEquals(true, python.call("connected"))
        opened += session.start()
    }

    private fun assertRefused(connect: () -> Unit) {
        assertThrows(HandshakeFailed::class.java) { connect() }
        assertEquals(false, python.call("connected"))
    }

    private fun edit(action: String, vararg args: Any?) =
        python.call("edit", "store" to pc["store"], "action" to action, "args" to args.toList())

    private fun onPc(n: Int) = song(n).let { mapOf("id" to it.id, "title" to it.title) }

    private fun addSong(n: Int, size: Int): ByteArray {
        val data = ByteArray(size).also { Random(n.toLong()).nextBytes(it) }
        store.addTrack(song(n))
        audio.adopt(song(n).id, File(audio.root, "incoming").apply { writeBytes(data) }, "audio/mp4")
        return data
    }

    @Test
    fun `pair with the code, then reconnect without it`() {
        val code = code()
        assertEquals("Søren's PC & more", code.name)
        assertEquals("AA:BB:CC:DD:EE:FF", code.bluetoothAddress)
        val first = connector().pair(stream(), code).also(::use)
        assertEquals("Søren's PC", store.peers().single().name)
        assertEquals(listOf(listOf("My phöne", store.deviceId)), python.call("peers"))
        first.close()
        assertEquals(store.peers().single().deviceId, reconnect().peer.deviceId)
    }

    @Test
    fun `used, expired and wrong codes are refused and save nothing`() {
        val code = code()
        python.call("advance", "seconds" to 120L)
        assertRefused { connector().pair(stream(), code) }

        val uri = python.call("offer") as String
        fun altered(field: String) = PairingCode.parse(uri.replace(Regex("&$field=.."), "&$field=zz"))
        assertRefused { connector().pair(stream(), altered("s")) }
        assertRefused { connector().pair(stream(), altered("k")) }
        assertRefused { connector().pair(stream(), altered("t")) }
        assertEquals(emptyList<Peer>(), store.peers())
        assertEquals(emptyList<Any>(), python.call("peers"))

        val good = PairingCode.parse(uri) // the wrong tries did not use it up
        connector().pair(stream(), good).also(::use).close()
        assertRefused { connector().pair(stream(), good) }
    }

    @Test
    fun `only the paired key can reconnect`() {
        pair().close()
        assertRefused { connector(Identity.generate()).reconnect(stream(), store.peers().single()) }
    }

    private fun picture(n: Int, size: Int) =
        byteArrayOf(-1, -40, -1, -64, 0, 17, 8, 0, 64, 0, 64) + ByteArray(size).also { Random(n.toLong()).nextBytes(it) }

    private fun ByteArray.hex() = joinToString("") { "%02x".format(it) }

    private fun onPc(trackId: String) = python.call("extras", "track_id" to trackId) as List<*>

    @Test
    fun `covers and lyrics travel both ways, and only what is lacking`() {
        val ids = (0..4).map { song(it).id }
        for (n in 0..4) store.addTrack(song(n))
        val session = pair()
        python.call("sync")

        val shared = picture(1, 40_000)
        for (n in 0..1) python.call("add_cover", "track_id" to ids[n], "hex" to shared.hex())
        val own = picture(2, 100)
        audio.covers.adopt(ids[1], own)
        audio.covers.adopt(ids[2], own)
        fun pcLyrics(n: Int, text: String, timed: Boolean) =
            python.call("set_lyrics", "track_id" to ids[n], "text" to text, "timed" to timed)
        pcLyrics(0, "[00:01.00]é \"quoted\"\n[00:02.00]Two", true)
        pcLyrics(1, "Plain", false)
        pcLyrics(3, "[00:01.00]Better", true)
        python.call("set_lyrics", "track_id" to "yt:not in here", "text" to "Words", "timed" to false)
        store.setLyrics(ids[1], Lyrics("Mine"))
        store.setLyrics(ids[3], Lyrics("Without times"))
        store.setLyrics(ids[4], Lyrics("From the phone 音楽", false, "Me"))

        val sync = session.syncExtras()
        assertEquals(listOf(3, false), listOf(sync.came, sync.isMore))
        assertArrayEquals(shared, audio.covers.find(ids[0])!!.readBytes())
        assertArrayEquals(own, audio.covers.find(ids[1])!!.readBytes())
        assertEquals(setOf(ids[0], ids[1], ids[2]), audio.covers.all().keys)
        assertEquals(Lyrics("[00:01.00]é \"quoted\"\n[00:02.00]Two", true, "Somebody"), store.lyrics(ids[0]))
        assertEquals("Mine", store.lyrics(ids[1])!!.text)
        assertTrue(store.lyrics(ids[3])!!.timed)
        assertNull(store.lyrics("yt:not in here"))
        assertEquals(0, session.syncExtras().came)

        assertEquals(listOf(2L, false), python.call("sync_extras"))
        assertEquals(own.hex(), onPc(ids[2])[0])
        assertEquals(listOf("From the phone 音楽", false, "Me"), onPc(ids[4])[1])

        python.call("add_cover", "track_id" to ids[4], "hex" to shared.hex())
        assertEquals(1, session.syncExtras().came) // found later, and the same picture isn't sent again
        assertEquals(audio.covers.find(ids[0]), audio.covers.find(ids[4]))
        assertFalse(session.isClosed)
    }

    @Test
    fun `out of time it goes on later`() {
        for (n in 0..2) store.addTrack(song(n))
        val session = pair()
        for (n in 0..2) python.call("add_cover", "track_id" to song(n).id, "hex" to picture(n, 50).hex())
        assertEquals(listOf(0, true), session.syncExtras(0).let { listOf(it.came, it.isMore) })
        assertEquals(3, session.syncExtras().came)
    }

    @Test
    fun `version 0_1_0 is never asked`() {
        store.addTrack(song(1))
        python.call("act_like_0_1_0")
        val session = pair()
        assertEquals(0, session.syncExtras().came)
        session.syncLibrary()
    }

    @Test
    fun `a bad list of covers is refused`() {
        val good = "a".repeat(64)
        for (cover in listOf(
            mapOf("sha256" to "../x", "size" to 5, "mime" to "image/jpeg"),
            mapOf("sha256" to good, "size" to 1_000_000, "mime" to "image/jpeg"),
            mapOf("sha256" to good, "size" to 5, "mime" to "image/svg+xml"),
        )) {
            assertThrows(ProtocolError::class.java) { remoteExtra(mapOf("track_id" to "yt:1", "cover" to cover)) }
        }
        assertThrows(ProtocolError::class.java) { remoteExtra(mapOf("track_id" to "yt:1", "lyrics" to "<b>")) }
    }

    @Test
    fun `libraries sync both ways`() {
        val p = edit("create_playlist", "From PC 🎵") as String
        for (n in 0 until 300) edit("add_to_playlist", p, onPc(n)) // several batches
        val q = store.createPlaylist("From phone 音楽")
        for (n in 200 until 500) store.addToPlaylist(q, song(n))
        val session = pair()
        session.syncLibrary()
        python.call("sync")
        assertEquals(500, store.tracks().size)
        assertEquals((0 until 300).map { song(it).id }, store.items(p).map { it.track.id })
        val view = python.call("view", "store" to pc["store"]).asObject()!!
        assertEquals(500, (view["tracks"] as List<*>).size)
        assertEquals(
            store.playlists().associate { it.name to store.items(it.id).map { i -> listOf(i.id, i.track.id) } },
            (view["playlists"] as List<*>).associate { (it as List<*>)[1] to it[4] },
        )
    }

    @Test
    fun `a change on the PC can be pulled from the callback`() {
        val session = connector().pair(stream(), code())
        val failure = AtomicReference<Exception>()
        session.onLibraryChanged = {
            try {
                session.syncLibrary()
            } catch (e: Exception) {
                failure.set(e)
            }
        }
        use(session)
        edit("add_track", onPc(1))
        python.call("notify")
        waitFor("the pull") { store.tracks().isNotEmpty() || failure.get() != null }
        assertNull(failure.get())
        session.notifyLibraryChanged()
        waitFor("the PC to hear of a change") { python.call("library_changes") == 1L }
    }

    @Test
    fun `a large removal asks first`() {
        for (n in 0 until 4) edit("create_playlist", "P$n")
        val session = pair()
        session.syncLibrary()
        for (p in store.playlists()) edit("delete_playlist", p.id)
        assertThrows(LargeRemoval::class.java) { session.syncLibrary() }
        assertEquals(4, store.playlists().size)
        assertEquals(4, session.syncLibrary(allowLargeRemoval = true).playlists.size)
        assertEquals(0, store.playlists().size)
    }

    @Test
    fun `audio copies both ways`() {
        val fromPc = python.call("add_song", "n" to 1L, "size" to 700_001L).asObject()!!
        val mine = addSong(2, 600_007)
        val session = pair()
        session.syncLibrary()
        python.call("sync")

        val f = session.missingFiles().single()
        val progress = ArrayList<Long>()
        val copy = session.copyFile(f) { done, _ -> progress += done }
        assertEquals(fromPc["sha256"], copy.sha256)
        assertArrayEquals(File(fromPc["path"] as String).readBytes(), audio.find(f.trackId)!!.readBytes())
        assertEquals(700_001L, progress.last())
        assertEquals(emptyList<AudioFile>(), session.missingFiles())

        assertEquals(listOf(AudioFolder.sha256(mine.inputStream())), python.call("copy_missing"))
    }

    @Test
    fun `an interrupted copy continues where it stopped`() {
        python.call("add_song", "n" to 1L, "size" to 900_000L)
        val session = pair()
        session.syncLibrary()
        val f = session.missingFiles().single()
        val worker = thread {
            try {
                session.copyFile(f) { _, _ -> Thread.currentThread().interrupt() }
            } catch (_: InterruptedException) {
            }
        }
        worker.join(5000)
        assertNull(audio.find(f.trackId))
        session.close()
        val again = reconnect()
        val progress = ArrayList<Long>()
        again.copyFile(f) { done, _ -> progress += done }
        assertTrue(progress.first() > 262_144, "$progress")
        assertEquals(900_000L, progress.last())
    }

    @Test
    fun `a damaged copy is thrown away`() {
        python.call("add_song", "n" to 1L, "size" to 300_000L)
        val session = pair()
        session.syncLibrary()
        val f = session.missingFiles().single()
        python.call("damage", "track_id" to f.trackId)
        assertThrows(ProtocolError::class.java) { session.copyFile(f) }
        assertEquals(0, audio.root.list()!!.size)
    }

    @Test
    fun `seeking reads the right bytes, and errors don't end the link`() {
        val song = python.call("add_song", "n" to 1L, "size" to 300_000L).asObject()!!
        val data = File(song["path"] as String).readBytes()
        val session = pair()
        session.syncLibrary()
        val f = session.missingFiles().single()
        assertArrayEquals(data.copyOfRange(123_456, 173_456), session.read(f, 123_456, 50_000))
        assertArrayEquals(data.copyOfRange(299_990, 300_000), session.read(f, 299_990, 50_000))
        assertEquals(0, session.read(f, 300_000, 10).size)
        assertThrows(RemoteError::class.java) { session.read(f, -5, 10) }
        assertThrows(RemoteError::class.java) { session.read(f.copy(sha256 = "0".repeat(64)), 0, 10) }
        repeat(100) { assertEquals(10, session.read(f, it * 10L, 10).size) } // more than may be open at once
        val tenAtOnce = List(40) { CompletableFuture.supplyAsync { session.read(f, it * 5000L, 5000) } }
        tenAtOnce.forEachIndexed { i, got -> assertArrayEquals(data.copyOfRange(i * 5000, (i + 1) * 5000), got.get()) }
        assertFalse(session.isClosed)
    }

    @Test
    fun `music the PC plays goes ahead of what it copies`() {
        addSong(1, 2_000_000)
        val session = pair(slowly = true)
        python.call("sync")
        assertEquals(listOf("playing", "bulk"), python.call("read_while_copying"))
        assertFalse(session.isClosed)
    }

    @Test
    fun `unpairing removes both sides and blocks a return`() {
        val session = pair()
        val peer = store.peers().single()
        session.unpair()
        waitFor("the PC to forget") { python.call("peers") == emptyList<Any>() }
        assertEquals(emptyList<Peer>(), store.peers())
        assertRefused { connector().reconnect(stream(), peer) }

        pair()
        python.call("unpair")
        waitFor("the phone to forget") { store.peers().isEmpty() }
    }

    @Test
    fun `a lost link ends waiting calls and is reported once`() {
        val session = connector().pair(stream(), code())
        val closed = AtomicInteger()
        session.onClosed = { closed.incrementAndGet() }
        use(session)
        python.call("hang_up")
        waitFor("the callback") { closed.get() == 1 }
        assertThrows(LinkClosed::class.java) { session.syncLibrary() }
        session.close()
        assertEquals(1, closed.get())
    }

    @Test
    fun `malformed messages end the link, unknown ones don't`() {
        fun json(text: String) = "00" + text.toByteArray().joinToString("") { "%02x".format(it) }
        val session = pair()
        python.call("send_raw", "hex" to json("""{"t":"from.the.future","x":1.5}"""))
        python.call("send_raw", "hex" to json("""{"t":"cancel","req":99}"""))
        assertEquals(0, session.remoteFiles().size)
        session.close()
        for (bad in listOf(
            "", "07", "0100", "00ff", json("[]"), json("{}"), json("""{"t":"cancel"}"""),
            json("""{"t":"sync.get","req":0,"vv":{}}"""), json("""{"t":"sync.get","req":1,"vv":[]}"""),
            json("""{"t":"file.get","req":1,"track_id":"x","sha256":"x","offset":"0","length":1}"""),
        )) {
            val next = reconnect()
            python.call("send_raw", "hex" to bad)
            waitFor("the link to end after $bad") { next.isClosed }
        }
    }

    @Test
    fun `silence ends a link`() {
        ServerSocket(0).use { server ->
            val socket = Socket("127.0.0.1", server.localPort)
            val stream = ByteStream(socket.getInputStream(), socket.getOutputStream(), socket::close)
            val other = server.accept()
            stream.closeWhenSilentFor(1)
            repeat(4) {
                Thread.sleep(400)
                other.getOutputStream().write(1)
                stream.read(1)
            }
            stream.closeAfter(1) // a handshake's limit doesn't start again when data comes
            val start = System.nanoTime()
            thread(isDaemon = true) {
                while (!socket.isClosed) {
                    other.getOutputStream().write(1)
                    Thread.sleep(100)
                }
            }
            assertThrows(LinkClosed::class.java) { while (true) stream.read(1) }
            assertTrue(System.nanoTime() - start in 900_000_000..3_000_000_000)
        }
    }

    @Test
    fun `other QR codes are refused`() {
        val uri = python.call("offer") as String
        for (bad in listOf(
            "", "https://example.com", "tunelink://other?v=1", uri.replace("v=1", "v=2"), uri.replace("&t=", "&x="),
            uri.replace("&k=", "&k=AA"), uri.replace("&n=", "&n=%zz"),
        )) {
            assertThrows(InvalidPairingCode::class.java, { PairingCode.parse(bad) }, bad)
        }
        assertNull(PairingCode.parse(uri.substringBefore("&a=") + "&a=evil").bluetoothAddress)
        assertEquals(emptyList<String>(), PairingCode.parse(uri).networkAddresses)
        val network = "192.168.1.20:47800,8.8.8.8:47800,example.com:47800,10.0.0.300:47800,10.0.0.5:80,127.0.0.1:47800,10.0.0.5%3A47801"
        assertEquals(listOf("192.168.1.20:47800", "10.0.0.5:47801"), PairingCode.parse("$uri&w=$network").networkAddresses)
    }

    @Test
    fun `the identity is stored encrypted, and replaced if it can't be opened`() {
        fun aes() = KeyGenerator.getInstance("AES").generateKey()
        val file = File(folder, "identity")
        val key = aes()
        val first = IdentityFile(file) { key }.loadOrCreate()
        assertArrayEquals(first.publicKey, IdentityFile(file) { key }.loadOrCreate().publicKey)
        assertFalse(file.readBytes().toList().windowed(32).contains(first.privateKey.toList()))
        val otherPhone = aes()
        val second = IdentityFile(file) { otherPhone }.loadOrCreate()
        assertFalse(first.publicKey.contentEquals(second.publicKey))
        assertArrayEquals(second.publicKey, IdentityFile(file) { otherPhone }.loadOrCreate().publicKey)
    }
}
