package tunelink

import com.google.zxing.BarcodeFormat
import com.google.zxing.qrcode.QRCodeWriter
import java.nio.file.Path
import java.util.Random
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.junit.jupiter.api.io.TempDir
import tunelink.core.AudioFile
import tunelink.core.AudioFolder
import tunelink.core.SmartShuffle
import tunelink.core.Store
import tunelink.core.Track
import tunelink.media.Downloads
import tunelink.media.Extras
import tunelink.media.HelperYouTube
import tunelink.media.Helper
import tunelink.media.MediaFailed
import tunelink.play.Dealer
import tunelink.play.Place
import tunelink.play.PlayedSongs
import tunelink.play.RemoteSong
import tunelink.play.Songs
import tunelink.scan.CodeReader

class PlayTest {
    @TempDir lateinit var folder: Path
    private val store = Store(TestDatabase())

    @Test fun `the dealer stays in its place until stopped`() {
        val songs = listOf(song(1), song(2), song(3))
        songs.forEach(store::addTrack)
        var there = songs
        val dealer = Dealer(SmartShuffle(store, Random(1))) { there }
        assertNull(dealer.next())
        val first = dealer.start(Place.LIBRARY)!!
        repeat(20) { assertNotEquals(first, dealer.next(after = first.id)) } // also before it counts as played
        dealer.played(first.id)
        repeat(20) { assertNotEquals(first, dealer.next()) } // drawing ahead doesn't count as playing
        there = emptyList()
        assertNull(dealer.next())
        assertNull(dealer.start(Place("p", "Empty")))
        dealer.stop()
        there = songs
        assertNull(dealer.next())
    }

    @Test fun `opens a song here first, then on the PC`() {
        val audio = AudioFolder(folder.toFile(), store)
        val bytes = Random(3).let { r -> ByteArray(400_000).also(r::nextBytes) }
        val asked = ArrayList<Int>()
        val remote = object : RemoteSong {
            override val file = AudioFile("file:a", "", bytes.size.toLong(), "", "audio/mp4")
            override fun read(position: Long, length: Int): ByteArray {
                asked += length
                return bytes.copyOfRange(position.toInt(), minOf(bytes.size, position.toInt() + length))
            }
        }
        var isConnected = true
        val none = Helper({ error("not used") }, { emptyMap() }, { _, _ -> })
        val scope = CoroutineScope(Dispatchers.Default)
        val web = HelperYouTube(none)
        val extras = Extras(scope, store, audio.covers, web, testSettings(), MutableStateFlow(true)) {}
        val downloads = Downloads(scope, web, audio, extras) {}
        val played = PlayedSongs(scope, folder.resolve("played").toFile()) { _, _, _ -> error("not used") }
        val songs = Songs(audio, downloads, played) { if (isConnected) remote else null }
        val track = Track("file:a", "Mine")

        fun readAll(from: Int): ByteArray = songs.open(track).use { reader ->
            val out = ByteArray(bytes.size - from + 1)
            var done = 0
            while (true) {
                val n = reader.read((from + done).toLong(), out, done, minOf(9999, out.size - done))
                if (n < 0) break
                done += n
            }
            out.copyOf(done)
        }
        assertEquals(bytes.toList(), readAll(0).toList())
        assertEquals(32 * 1024, asked.first())
        assertEquals(bytes.drop(123_456), readAll(123_456).toList())

        val source = folder.resolve("new").toFile().apply { writeBytes(bytes) }
        audio.adopt(track.id, source, "audio/mp4")
        isConnected = false
        assertEquals(bytes.toList(), readAll(0).toList())
        assertThrows<MediaFailed> { songs.open(Track("file:b", "Not here")) }
    }

    @Test fun `reads a pairing code from a camera picture`() {
        val text = "tunelink://pair?v=1&n=PC&k=${"A".repeat(43)}&s=${"B".repeat(43)}&t=${"C".repeat(11)}"
        val code = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 300, 300)
        val stride = 704
        for ((dark, light) in listOf(20 to 220, 220 to 20)) {
            val picture = ByteArray(stride * 480) { 120 }
            for (y in 0 until 300) for (x in 0 until 300) {
                picture[(y + 90) * stride + 170 + x] = (if (code[x, y]) dark else light).toByte()
            }
            assertEquals(text, CodeReader().read(picture, stride, 640, 480))
        }
        assertNull(CodeReader().read(ByteArray(stride * 480), stride, 640, 480))
    }
}
