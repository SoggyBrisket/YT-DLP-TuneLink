package tunelink.core

import java.io.File
import java.util.Random
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.TestDatabase
import tunelink.repo
import tunelink.song

class StoreTest {
    private val pc = Store(TestDatabase())
    private val phone = Store(TestDatabase())

    private fun pull(into: Store, from: Store, allow: Boolean = true): Removals {
        fun once() = from.changesSince(into.known()).let { into.merge(it.records, it.known, allow) }
        return try {
            once()
        } catch (_: PullAgain) {
            once()
        }
    }

    private fun sync(a: Store, b: Store) {
        pull(a, b)
        pull(b, a)
        pull(a, b)
    }

    private fun titles(s: Store, playlist: String) = s.items(playlist).map { it.track.title }

    private fun view(s: Store) = s.tracks() to s.playlists().map { it to s.items(it.id) }

    @Test
    fun `a backup brings back only what is missing`() {
        val p = pc.createPlaylist("Mix")
        for (n in 0..2) pc.addToPlaylist(p, song(n))
        pc.like(song(0).id)
        val saved = pc.backup()
        assertEquals(setOf("kind", "id", "fields", "stamp"), saved.flatMap { it.asObject()!!.keys }.toSet())
        assertEquals(Restored(3, 1, 3, 1), phone.restore(saved))
        assertEquals(view(pc) to pc.scores(), view(phone) to phone.scores())
        assertEquals(saved, phone.backup()) // also the old stamps
        pc.renamePlaylist(p, "Newer")
        pc.moveItem(pc.items(p)[0].id, 2)
        val now = view(pc)
        val known = pc.known()
        assertEquals(Restored(), pc.restore(saved))
        assertEquals(now to known, view(pc) to pc.known())
        pc.removeTrack(song(1).id)
        pc.deletePlaylist(p)
        assertEquals(Restored(1, 1, 1, 0), pc.restore(saved))
        assertEquals(now, view(pc))
        sync(phone, pc) // the phone has only the old name and order
        assertEquals(now, view(phone))
        assertEquals(now, view(pc))
    }

    @Test
    fun `one bad record stops the whole backup, and the future is cut short`() {
        pc.addTrack(song(1))
        val good = pc.backup().single().asObject()!!
        for (bad in listOf(null, emptyMap(), good + ("kind" to "peer"), good + ("stamp" to listOf(-1L, "a")))) {
            assertThrows(InvalidRecord::class.java) { phone.restore(listOf(good, bad)) }
            assertTrue(phone.tracks().isEmpty())
        }
        val early = Store(TestDatabase()) { 1000 }
        early.restore(listOf(good + ("stamp" to listOf((1L shl 62) - 1, "a"))))
        assertEquals(listOf(1000L shl 16, "a"), early.backup().single().asObject()!!["stamp"])
        pull(phone, early)
        assertEquals(1, phone.tracks().size)
    }

    @Test
    fun `files that are no backup`() {
        fun read(text: String) = BackupFile.read(text.byteInputStream())
        val others = listOf(
            "", "[]", "{}", "[".repeat(100_000), "\u0000",
            """{"tunelink_backup": 1, "made_at": 1, "from": "pc"}""",
            """{"tunelink_backup": 1, "made_at": 1, "from": "pc", "records": [], "settings": []}""",
        )
        for (text in others) assertTrue("isn't a TuneLink" in assertThrows(NoBackup::class.java) { read(text) }.message!!, text.take(80))
        assertThrows(NoBackup::class.java) { BackupFile.read(byteArrayOf(0x7b, -1).inputStream()) }
        assertTrue("Update" in assertThrows(NoBackup::class.java) { read("""{"tunelink_backup": 2}""") }.message!!)
    }

    @Test
    fun `playlist order and moves`() {
        val p = pc.createPlaylist("  My \u00a0 mix\n")
        assertEquals("My mix", pc.playlists().single().name)
        val ids = (0..3).map { pc.addToPlaylist(p, song(it)) }
        pc.moveItem(ids[3], 0)
        pc.moveItem(ids[0], 99)
        assertEquals(listOf("Song 3", "Song 1", "Song 2", "Song 0"), titles(pc, p))
        pc.removeItem(ids[1])
        assertEquals(listOf("Song 3", "Song 2", "Song 0"), titles(pc, p))
        pc.restoreItem(ids[1])
        assertEquals(listOf("Song 3", "Song 1", "Song 2", "Song 0"), titles(pc, p))
    }

    @Test
    fun `removing a song can be undone completely`() {
        val p = pc.createPlaylist("Mix")
        pc.addToPlaylist(p, song(1))
        pc.addToPlaylist(p, song(2))
        val before = view(pc)
        val items = pc.removeTrack(song(1).id)
        assertEquals(listOf("Song 2"), titles(pc, p))
        assertEquals(listOf(song(1)), pc.removedTracks())
        pc.restoreTrack(song(1).id, items)
        assertEquals(before, view(pc))
    }

    @Test
    fun `songs added at the same spot can still be reordered`() {
        val p = pc.createPlaylist("Mix")
        sync(pc, phone)
        pc.addToPlaylist(p, song(1))
        phone.addToPlaylist(p, song(2))
        sync(pc, phone)
        assertEquals(view(pc), view(phone))
        pc.addToPlaylist(p, song(3))
        pc.moveItem(pc.items(p)[2].id, 1)
        assertEquals("Song 3", titles(pc, p)[1])
    }

    @Test
    fun `an edit beats a deletion that had not seen it`() {
        val p = pc.createPlaylist("Mix")
        pc.addToPlaylist(p, song(1))
        sync(pc, phone)
        phone.addToPlaylist(p, song(2))
        pc.deletePlaylist(p)
        sync(pc, phone)
        assertEquals(view(pc), view(phone))
        assertEquals(listOf("Song 1", "Song 2"), titles(pc, p))
    }

    @Test
    fun `a deletion notes everything this device knew, as the PC's does`() {
        pc.addTrack(song(1))
        sync(pc, phone)
        phone.addTrack(song(2))
        phone.removeTrack(song(1).id)
        val removed = phone.changesSince(Known(emptyMap())).records.single { it.id == song(1).id }
        assertEquals(phone.known().vv, removed.seen)
        assertEquals(2, removed.seen.size)
    }

    @Test
    fun `a large removal needs a yes and changes nothing before`() {
        val lists = (0 until 5).map { pc.createPlaylist("P$it") }
        sync(pc, phone)
        lists.take(4).forEach { phone.deletePlaylist(it) }
        val before = pc.known()
        val asked = assertThrows(LargeRemoval::class.java) { pull(pc, phone, allow = false) }
        assertEquals(4, asked.removals.playlists.size)
        assertEquals(5, pc.playlists().size)
        assertEquals(before, pc.known())
        pull(pc, phone)
        assertEquals(1, pc.playlists().size)
    }

    @Test
    fun `a song deleted elsewhere stays here and out of there`() {
        pc.addTrack(song(1))
        val mix = pc.createPlaylist("Mix")
        pc.addToPlaylist(mix, song(1))
        sync(pc, phone)
        phone.removeTrack(song(1).id)
        assertEquals(emptyList<String>(), pull(pc, phone).tracks)
        assertEquals(listOf(song(1).title), titles(pc, mix))
        assertEquals(1, pc.playlists().single().trackCount)
        // Using it where it was kept doesn't bring it back where it was deleted.
        val other = pc.createPlaylist("Other")
        pc.addToPlaylist(other, song(1))
        pc.keepEverything()
        sync(pc, phone)
        assertEquals(emptyList<Track>(), phone.tracks())
        assertEquals(emptyList<String>(), titles(phone, mix) + titles(phone, other))
        assertEquals(setOf(0), phone.playlists().map { it.trackCount }.toSet())
        // A device that never had it doesn't get it.
        val new = Store(TestDatabase())
        sync(pc, new)
        assertEquals(emptyList<Track>(), new.tracks())
        pc.removeTrack(song(1).id)
        sync(pc, phone)
        assertEquals(emptyList<Track>(), pc.tracks() + phone.tracks())
        // Added again by the person, it is a song like any other.
        phone.addTrack(song(1))
        sync(pc, phone)
        assertEquals(listOf(song(1).id), pc.tracks().map { it.id })
    }

    @Test
    fun `saying no to a large removal keeps everything, on both sides`() {
        val lists = (0 until 4).map { pc.createPlaylist("P$it") }
        sync(pc, phone)
        lists.forEach { phone.deletePlaylist(it) }
        assertThrows(LargeRemoval::class.java) { pull(pc, phone, allow = false) }
        pc.keepEverything()
        assertEquals(Removals(emptyList(), emptyList(), 0), pull(pc, phone, allow = false))
        pull(phone, pc)
        assertEquals(4, pc.playlists().size)
        assertEquals(4, phone.playlists().size)
    }

    /** A phone put back from a backup, after the PC had seen four songs more. Then it is used again. */
    private fun restoredPhone(folder: File, songsInBackup: Int, changesSince: Int): Store {
        val copy = File(folder, "backup.db")
        Store(TestDatabase(File(folder, "phone.db").path)).use { original ->
            repeat(songsInBackup) { original.addTrack(song(it)) }
            File(folder, "phone.db").copyTo(copy)
            for (n in 10..13) original.addTrack(song(n))
            sync(original, pc)
        }
        return Store(TestDatabase(copy.path)).also { for (n in 1..changesSince) it.addTrack(song(20 + n)) }
    }

    @Test
    fun `a restored backup syncs, whoever pulls first and however much it changed since`(@TempDir folder: File) {
        for (inBackup in 0..1) for (changes in listOf(0, 1, 4, 9)) for (restoredFirst in listOf(true, false)) {
            val own = File(folder, "$inBackup-$changes-$restoredFirst").apply { mkdir() }
            val restored = restoredPhone(own, inBackup, changes)
            if (restoredFirst) sync(restored, pc) else sync(pc, restored)
            assertEquals(view(restored), view(pc))
            val expected = (0 until inBackup) + (10..13) + (1..changes).map { 20 + it }
            assertTrue(pc.tracks().containsAll(expected.map { song(it) }), own.name)
        }
    }

    @Test
    fun `a third device gets everything from a restored one at once`(@TempDir folder: File) {
        val restored = restoredPhone(folder, 1, 1)
        restored.changesSince(pc.known()) // the PC asks, which starts the recovery
        val third = Store(TestDatabase())
        third.addTrack(song(30))
        pull(third, restored)
        assertEquals(3, third.tracks().size) // 0, 21 and 30
        sync(third, pc)
        sync(restored, pc)
        sync(third, pc)
        assertEquals(view(pc), view(third))
        assertEquals(view(pc), view(restored))
        assertEquals(7, pc.tracks().size)
    }

    @Test
    fun `a song deleted after a restore stays deleted there`(@TempDir folder: File) {
        var turn = 0
        for (songs in listOf(0, 9)) for (restoredFirst in listOf(true, false)) {
            val own = File(folder, "$songs$restoredFirst").apply { mkdir() }
            val gone = song(50 + ++turn) // the PC keeps the earlier ones
            pc.addTrack(gone)
            val restored = Store(TestDatabase(File(own, "a.db").path)).use {
                sync(it, pc)
                File(own, "a.db").copyTo(File(own, "backup.db"))
                it.addTrack(song(1))
                sync(it, pc)
                Store(TestDatabase(File(own, "backup.db").path))
            }
            restored.removeTrack(gone.id)
            for (n in 1..songs) restored.addTrack(song(10 + n))
            if (restoredFirst) sync(restored, pc) else sync(pc, restored)
            assertFalse(gone in restored.tracks())
            assertTrue(gone in pc.tracks()) // sync deletes no song
            assertTrue(song(1) in pc.tracks())
        }
    }

    @Test
    fun `restores are recognised, and marks merged, as in the shared vectors`() {
        val vectors = Json.parse(repo.resolve("protocol/restore-vectors.json").readText()).asObject()!!
        fun cases(name: String) = (vectors[name] as List<*>).map { it.asObject()!! }.also { assertTrue(it.isNotEmpty()) }
        fun known(value: Any?) = value.asObject()!!.let { Known(versionVector(it["vv"]), it["marks"].asObject()!!.mapValues { m -> m.value as String }) }
        for (case in cases("restored")) {
            val db = TestDatabase()
            val store = Store(db)
            db.execute("UPDATE meta SET value='\"me\"' WHERE key='actor'")
            db.execute("UPDATE meta SET value=? WHERE key='vv'", "{\"me\":${case["own"]}}")
            for (run in case["runs"] as List<*>) (run as List<*>).let { db.execute("INSERT INTO runs VALUES (?,?)", it[0]!!, it[1]!!) }
            store.changesSince(known(case["peer"]))
            assertEquals(case["restored"], "me" !in store.known().vv, "$case")
        }
        for (case in cases("merged")) assertEquals(case["marks"], known(case["mine"]).merge(known(case["theirs"])).marks, "$case")
    }

    @Test
    fun `opening the app again is not a restore`(@TempDir folder: File) {
        val path = File(folder, "a.db").path
        val actors = HashSet<String>()
        repeat(6) { n ->
            Store(TestDatabase(path)).use {
                if (n != 2) it.addTrack(song(n)) // one time without changes
                sync(it, pc)
                sync(pc, it)
                actors += it.known().vv.keys
                assertEquals(it.known(), pc.known())
            }
        }
        assertEquals(1, actors.size)
    }

    @Test
    fun `a library from before marks starts using them`(@TempDir folder: File) {
        val path = File(folder, "a.db").path
        Store(TestDatabase(path)).use { it.addTrack(song(1)) }
        TestDatabase(path).use { it.execute("DROP TABLE runs") }
        val copy = File(path).copyTo(File(folder, "copy.db"))
        Store(TestDatabase(path)).use {
            assertEquals(emptyMap<String, String>(), it.known().marks)
            sync(pc, it)
            it.addTrack(song(2))
            assertEquals(it.known().vv.keys, it.known().marks.keys)
            sync(pc, it)
        }
        val restored = Store(TestDatabase(copy.path)) // a backup from before marks
        for (n in 3..6) restored.addTrack(song(n))
        sync(pc, restored)
        assertEquals((1..6).map { song(it) }, pc.tracks())
        assertEquals(view(pc), view(restored))
    }

    @Test
    fun `malformed marks are refused`() {
        val vv = mapOf("a" to 1L)
        assertEquals(Known(vv), Known.parse(vv, null))
        assertEquals("0123456789abcdef", Known.parse(vv, mapOf("a" to "0123456789abcdef")).marks["a"])
        for (bad in listOf("x", mapOf("a" to 5L), mapOf("a" to "0123456789ABCDEF"), mapOf("a" to "012"),
            mapOf("b" to "0123456789abcdef"), mapOf("a" to null))) {
            assertThrows(InvalidRecord::class.java, { Known.parse(vv, bad) }, "$bad")
        }
    }

    @Test
    fun `text that is not valid Unicode is repaired before it is stored`() {
        pc.addTrack(Track("yt:abcdefghijk", "half \ud83d emoji"))
        assertEquals("half \ufffd emoji", pc.tracks().single().title)
    }

    @Test
    fun `an edit the PC would refuse is refused here, and undone`() {
        val before = pc.known()
        assertThrows(InvalidRecord::class.java) { pc.addTrack(Track("yt:abcdefghijk", "x".repeat(20_000))) }
        assertThrows(NoSuchElementException::class.java) { pc.renamePlaylist("nope", "x") }
        assertEquals(before, pc.known())
        assertEquals(emptyList<Track>(), pc.tracks())
    }

    @Test
    fun `the library survives closing the app`(@TempDir folder: File) {
        val path = File(folder, "a.db").path
        val key = ByteArray(32) { it.toByte() }
        val first = Store(TestDatabase(path))
        val p = first.createPlaylist("Mix")
        first.addToPlaylist(p, song(1))
        first.addPeer(Peer(key, "pc-1", "PC", 5))
        val id = first.deviceId
        first.close()
        val second = Store(TestDatabase(path))
        assertEquals(id, second.deviceId)
        assertEquals(listOf("Song 1"), titles(second, p))
        assertEquals(listOf(Peer(key, "pc-1", "PC", 5)), second.peers())
        second.removePeer(second.peers().single())
        assertEquals(emptyList<Peer>(), second.peers())
    }

    @Test
    fun `a library from 0_1_0 opens with everything in it`(@TempDir folder: File) {
        val path = File(folder, "library.db").path
        Store(TestDatabase(path)).use {
            it.addToPlaylist(it.createPlaylist("Kept"), song(1))
            it.like(song(1).id)
        }
        // That version made exactly these tables, without the later ones.
        TestDatabase(path).use { db -> for (t in listOf("covers", "lyrics", "looked")) db.execute("DROP TABLE $t") }
        repeat(2) {
            Store(TestDatabase(path)).use {
                assertEquals(listOf(song(1)), it.tracks())
                assertEquals(1, it.playlists().single().trackCount)
                assertEquals(10, it.score(song(1).id))
                assertEquals(0, it.extrasAfter(0).second)
                assertNull(it.lyrics(song(1).id))
            }
        }
        Store(TestDatabase(path)).use {
            it.setLyrics(song(1).id, Lyrics("Words"))
            it.setLooked(song(1).id, setOf("cover"))
        }
        Store(TestDatabase(path)).use {
            assertEquals(Lyrics("Words"), it.lyrics(song(1).id))
            assertEquals(setOf(song(1).id to "cover"), it.looked(60_000))
            assertEquals(1, it.extrasRev())
        }
    }

    @Test
    fun `details only fill gaps and do not revive`() {
        val a = Store(TestDatabase())
        val b = Store(TestDatabase())
        a.addTrack(song(1))
        sync(a, b)
        val found = song(1).copy(title = "Other", album = "LP", year = 1999)
        assertTrue(b.amendTrack(found))
        assertFalse(b.amendTrack(found.copy(album = "Else")))
        assertFalse(b.amendTrack(song(2)))
        assertEquals(1, b.amendments)
        a.removeTrack(song(1).id)
        sync(a, b)
        assertEquals(emptyList<Track>(), a.tracks())
        assertEquals(1, b.tracks().size) // b keeps it
        a.restoreTrack(song(1).id)
        sync(a, b)
        assertEquals(song(1).copy(album = "LP", year = 1999), a.track(song(1).id))
        assertEquals(a.tracks(), b.tracks())
    }

    @Test
    fun `ranks stay ordered under random inserts, and short when appending`() {
        val random = Random(1)
        val keys = ArrayList<String>()
        repeat(3000) {
            val i = random.nextInt(keys.size + 1)
            keys.add(i, Rank.between(keys.getOrNull(i - 1), keys.getOrNull(i)))
        }
        assertEquals(keys.toSortedSet().toList(), keys)
        assertFalse(keys.any { !Rank.isValid(it) })
        var last: String? = null
        repeat(3000) { last = Rank.between(last, null) }
        assertTrue(last!!.length < 60)
    }
}
