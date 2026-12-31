package tunelink

import java.io.File
import java.io.IOException
import java.nio.file.Path
import java.util.Collections
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.junit.jupiter.api.io.TempDir
import tunelink.core.Track
import tunelink.media.MediaFailed
import tunelink.play.PlayedSongs
import tunelink.play.SongReader

class PlayedSongsTest {
    @TempDir lateinit var folder: Path
    private val scope = CoroutineScope(Dispatchers.Default)
    private val root get() = folder.resolve("played").toFile()

    /** What was fetched, and what was stopped, in this order. */
    private val asked: MutableList<String> = Collections.synchronizedList(ArrayList())
    private val stopped: MutableList<String> = Collections.synchronizedList(ArrayList())

    /** Opens the second half of a song that has one. */
    private val rest = HashMap<String, CompletableDeferred<Unit>>()

    private val played by lazy { new() }

    private fun new() = PlayedSongs(scope, root, settleMillis = 0) { track, folder, onProgress ->
        asked += track.id
        val file = File(folder, "audio.m4a")
        try {
            file.writeBytes(ByteArray(5) { it.toByte() })
            onProgress(5, 10)
            rest[track.id]?.await()
            file.appendBytes(ByteArray(5) { (it + 5).toByte() })
            file
        } catch (e: kotlinx.coroutines.CancellationException) {
            stopped += track.id
            throw e
        }
    }

    @AfterEach fun close() = scope.cancel()

    private fun track(id: Any) = Track("yt:$id", "Song $id", listOf("Ann", "Bo"), "LP", 1000, "https://x/1", 1999)
    private fun hold(id: Any) = CompletableDeferred<Unit>().also { rest["yt:$id"] = it }

    private fun SongReader.at(position: Long): List<Int> {
        val out = ByteArray(10)
        val n = read(position, out, 0, 10)
        return out.take(maxOf(0, n)).map { it.toInt() }
    }

    private fun play(id: Any) {
        played.only(setOf("yt:$id"))
        played.open(played.get(track(id))).use { reader -> for (i in 0L..9L) assertEquals(i.toInt(), reader.at(i).first()) }
        played.heard("yt:$id")
        until { played.isHere("yt:$id") }
    }

    private fun until(what: () -> Boolean) = runBlocking { withTimeout(5000) { while (!what()) delay(5) } }

    @Test fun `plays what has arrived, and waits for the rest`() = runBlocking {
        val more = hold(1)
        played.open(played.get(track(1))).use { reader ->
            assertEquals(10, reader.size)
            assertEquals(listOf(0, 1, 2, 3, 4), reader.at(0))
            val late = async(Dispatchers.IO) { reader.at(7) }
            delay(50)
            assertFalse(late.isCompleted)
            assertFalse(played.isHere("yt:1"))
            more.complete(Unit)
            assertEquals(listOf(7, 8, 9), late.await())
            assertEquals(emptyList<Int>(), reader.at(10))
        }
        played.open(played.get(track(1))).close()
        assertEquals(listOf("yt:1"), asked) // a second time takes the copy
    }

    @Test fun `keeps the last 15, also after a restart`() {
        for (i in 1..16) play(i)
        assertNull(played.find("yt:1"))
        assertEquals(15 to 150L, played.size())
        play(2) // now the newest
        play(17)
        assertNull(played.find("yt:3"))
        File(root, "left over").mkdirs()

        val again = new()
        assertEquals(((4..16) + 2 + 17).map { "yt:$it" }, again.state.value.keys.toList())
        assertEquals(track(2), again.state.value["yt:2"])
        assertFalse(File(root, "left over").exists())
        assertEquals(15, root.listFiles { f -> f.isDirectory }!!.size)
        again.clear()
        assertEquals(0 to 0L, again.size())
        assertEquals(17, asked.size)
    }

    @Test fun `keeps as many as the person chose`() {
        var keep = 5
        val songs = PlayedSongs(scope, root, settleMillis = 0, keep = { keep }) { track, folder, _ ->
            File(folder, "a.m4a").apply { writeText(track.id) }
        }
        fun hear(id: Int) {
            songs.only(setOf("yt:$id"))
            songs.get(track(id))
            until { songs.isHere("yt:$id") }
        }
        (1..7).forEach(::hear)
        assertEquals((3..7).map { "yt:$it" }, songs.state.value.keys.toList())
        keep = 10
        (8..12).forEach(::hear)
        assertEquals(10, songs.size().first)
        songs.only(setOf("yt:3")) // plays again, so it isn't touched
        keep = 5
        songs.trim()
        assertEquals(listOf(3, 9, 10, 11, 12).map { "yt:$it" }, songs.state.value.keys.toList())
        assertEquals(5, root.listFiles { f -> f.isDirectory }!!.size)
        assertEquals(listOf(15, 5, 100, 40), listOf(null, 0, 999, 40).map(PlayedSongs::checked))
    }

    @Test fun `stops what nobody waits for, unless it is being saved`() = runBlocking {
        hold(1)
        played.open(played.get(track(1))).close()
        played.only(setOf("yt:2"))
        until { stopped == listOf("yt:1") && played.find("yt:1") == null }

        val more = hold(2)
        played.open(played.get(track(2))).close()
        val target = folder.resolve("new").toFile().apply { mkdirs() }
        val saving = async(Dispatchers.IO) { played.copyTo("yt:2", target) { _, _ -> } }
        delay(50)
        played.only(setOf("yt:3"))
        delay(50)
        more.complete(Unit)
        assertArrayEquals(ByteArray(10) { it.toByte() }, saving.await()!!.readBytes())
        assertEquals(listOf("yt:1"), stopped)
        assertNull(played.copyTo("yt:9", target) { _, _ -> })
    }

    @Test fun `coming back to a song that was just stopped`() = runBlocking {
        val slowEnd = CompletableDeferred<Unit>()
        var isHeld = true
        val songs = PlayedSongs(scope, root, settleMillis = 0) { track, folder, onProgress ->
            asked += track.id
            val file = File(folder, "a.m4a").apply { writeText("01234") }
            onProgress(5, 10)
            try {
                if (isHeld) awaitCancellation()
            } finally {
                withContext(NonCancellable) { if (isHeld) slowEnd.await() } // yt-dlp takes a moment to end
            }
            file.apply { appendText("56789") }
        }
        songs.open(songs.get(track(1))).close()
        songs.only(setOf("yt:2"))
        assertNull(songs.find("yt:1"))
        val again = songs.get(track(1))
        delay(250)
        assertEquals(listOf("yt:1"), asked) // one at a time, so it waits for the old one's end
        isHeld = false
        slowEnd.complete(Unit)
        songs.open(again).use { assertEquals(5, it.at(5).size) }
        until { songs.isHere("yt:1") && root.listFiles { f -> f.isDirectory }!!.size == 1 }
        assertEquals(listOf("yt:1", "yt:1"), asked)
    }

    @Test fun `skipping fetches only where it stops`() = runBlocking {
        val slow = PlayedSongs(scope, root, settleMillis = 200) { track, folder, _ ->
            asked += track.id
            File(folder, "a.m4a").apply { writeText("x") }
        }
        for (i in 1..5) {
            slow.only(setOf("yt:$i"))
            slow.get(track(i))
        }
        withTimeout(5000) { slow.state.first { it.keys == setOf("yt:1", "yt:5") || it.keys == setOf("yt:5") } }
        until { slow.isHere("yt:5") }
        assertTrue(asked - "yt:1" == listOf("yt:5"), asked.toString())
    }

    @Test fun `a song that goes first isn't held up by others`() = runBlocking {
        hold(2)
        played.open(played.get(track(2))).close() // got ready to follow
        played.only(setOf("yt:1", "yt:3"), first = "yt:3")
        until { stopped == listOf("yt:2") }
        val other = async(Dispatchers.IO) { runInterruptible { played.getInTurn(track(2)) } } // the player tries again
        played.getInTurn(track(3))
        until { played.isHere("yt:3") }
        assertFalse(other.isCompleted)
        rest.clear()
        played.only(setOf("yt:3", "yt:2"))
        other.await()
        until { played.isHere("yt:2") }
        assertEquals(listOf("yt:2", "yt:3", "yt:2"), asked)
    }

    @Test fun `says for how long YouTube holds a song back, and when it can start`() {
        val sound = CompletableDeferred<Unit>()
        val end = CompletableDeferred<Unit>()
        val songs = PlayedSongs(scope, root, settleMillis = 0) { _, folder, arrival ->
            arrival.held(12_000)
            sound.await()
            val file = File(folder, "a.m4a").apply { writeBytes(ByteArray(200_000)) }
            arrival(200_000, 300_000)
            end.await()
            file.apply { appendBytes(ByteArray(100_000)) }
        }
        assertEquals(0, songs.heldSeconds("yt:1"))
        songs.get(track(1))
        until { songs.heldSeconds("yt:1") == 12 }
        assertFalse(songs.canStart("yt:1"))
        sound.complete(Unit)
        until { songs.canStart("yt:1") }
        assertEquals(0, songs.heldSeconds("yt:1"))
        assertFalse(songs.isHere("yt:1"))
        end.complete(Unit)
        until { songs.isHere("yt:1") }
    }

    @Test fun `one that broke off can be fetched again`() {
        var isBroken = true
        val songs = PlayedSongs(scope, root, settleMillis = 0) { _, folder, onProgress ->
            val file = File(folder, "a.m4a").apply { writeText("01234") }
            onProgress(5, 10)
            delay(150)
            if (isBroken) throw MediaFailed("no internet")
            file.apply { appendText("56789") }
        }
        songs.open(songs.get(track(1))).use { reader ->
            assertEquals(5, reader.at(0).size)
            assertEquals("no internet", assertThrows<IOException> { reader.at(5) }.message)
        }
        until { songs.find("yt:1") == null }
        isBroken = false
        songs.open(songs.get(track(1))).use { assertEquals(5, it.at(5).size) }
    }
}
