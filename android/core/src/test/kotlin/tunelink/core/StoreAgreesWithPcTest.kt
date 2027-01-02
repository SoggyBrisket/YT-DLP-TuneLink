package tunelink.core

import java.io.File
import java.util.Random
import org.junit.jupiter.api.AfterAll
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestInstance
import org.junit.jupiter.api.io.TempDir
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.CsvSource
import org.junit.jupiter.params.provider.ValueSource
import tunelink.PythonError
import tunelink.PythonPeer
import tunelink.TestDatabase
import tunelink.song

/** Runs the same things through this code and the PC's. */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class StoreAgreesWithPcTest {
    private val python = PythonPeer()

    @AfterAll fun stop() = python.close()

    /** One library, whichever language it is written in. Values are plain JSON. */
    private interface Library {
        fun setClock(ms: Long)
        fun edit(action: String, vararg args: Any): Any?
        fun view(): Any?
        fun known(): Map<String, Any?>
        fun backup(to: String)
        fun close()
        fun changes(since: Any?): Map<String, Any?>

        /** False if the library was an old backup and wants to pull again. */
        fun merge(batch: Map<String, Any?>): Boolean
    }

    private inner class OnPc(path: String = ":memory:") : Library {
        val id = python.call("new_store", "path" to path)
        override fun setClock(ms: Long) { python.call("set_clock", "store" to id, "ms" to ms) }
        override fun edit(action: String, vararg args: Any) = python.call(
            "edit", "store" to id, "action" to action,
            "args" to args.map { if (it is Track) mapOf("id" to it.id, "title" to it.title, "artists" to it.artists) else it },
        )
        override fun view() = python.call("view", "store" to id)
        override fun known() = python.call("known", "store" to id).asObject()!!
        override fun backup(to: String) { python.call("backup", "store" to id, "path" to to) }
        override fun close() { python.call("close", "store" to id) }
        override fun changes(since: Any?) = python.call("changes", "store" to id, "since" to since).asObject()!!
        override fun merge(batch: Map<String, Any?>) = try {
            python.call("merge", "store" to id, "batch" to batch)
            true
        } catch (e: PythonError) {
            if (e.type != "PullAgain") throw e
            false
        }
    }

    private class OnPhone(private val path: String = ":memory:") : Library {
        private var now: Long? = null
        private val store = Store(TestDatabase(path)) { now ?: System.currentTimeMillis() }
        override fun setClock(ms: Long) { now = ms }
        override fun edit(action: String, vararg args: Any): Any? = when (action) {
            "add_track" -> store.addTrack(args[0] as Track)
            "create_playlist" -> store.createPlaylist(args[0] as String)
            "rename_playlist" -> store.renamePlaylist(args[0] as String, args[1] as String)
            "exclude_playlist" -> store.excludePlaylist(args[0] as String, args[1] as Boolean)
            "delete_playlist" -> store.deletePlaylist(args[0] as String)
            "restore_playlist" -> store.restorePlaylist(args[0] as String)
            "add_to_playlist" -> store.addToPlaylist(args[0] as String, args[1] as Track)
            "move_item" -> store.moveItem(args[0] as String, args[1] as Int)
            "remove_item" -> store.removeItem(args[0] as String)
            "restore_item" -> store.restoreItem(args[0] as String)
            "vote" -> if (args[1] as Boolean) store.like(args[0] as String) else store.dislike(args[0] as String)
            "remove_track" -> store.removeTrack(args[0] as String)
            else -> error(action)
        }
        override fun view() = mapOf(
            "tracks" to store.tracks().map { listOf(it.id, it.title, it.artists) }.sortedBy { it[0] as String },
            "playlists" to store.playlists().map { p ->
                listOf(p.id, p.name, p.trackCount.toLong(), p.isExcluded, store.items(p.id).map { listOf(it.id, it.track.id) })
            }.sortedBy { it[0] as String },
            "scores" to store.scores().mapValues { it.value.toLong() },
        )
        override fun known() = store.known().let { mapOf("vv" to it.vv, "marks" to it.marks) }
        override fun backup(to: String) { File(path).copyTo(File(to)) }
        override fun close() = store.close()
        override fun changes(since: Any?) = store.changesSince(parse(since)).let { batch ->
            val message = mapOf("records" to batch.records.map { it.toJson() }, "vv" to batch.known.vv, "marks" to batch.known.marks)
            Json.parse(Json.write(message)).asObject()!! // through text, as on the wire
        }
        private fun parse(message: Any?) = message.asObject()!!.let { Known.parse(it["vv"], it["marks"]) }
        override fun merge(batch: Map<String, Any?>) = try {
            store.merge((batch["records"] as List<*>).map(Record::parse), parse(batch), true)
            true
        } catch (_: PullAgain) {
            false
        }
    }

    private fun pull(into: Library, from: Library) {
        if (!into.merge(from.changes(into.known()))) check(into.merge(from.changes(into.known())))
    }

    private fun records(l: Library) = (l.changes(mapOf("vv" to emptyMap<String, Any>()))["records"] as List<*>)
        .map { it.asObject()!! }.associateBy { it["kind"] to it["id"] }

    @Suppress("UNCHECKED_CAST")
    private fun playlists(l: Library) = l.view().asObject()!!["playlists"] as List<List<Any>>

    @Suppress("UNCHECKED_CAST")
    private fun itemsOf(playlist: List<Any>) = (playlist[4] as List<List<String>>).map { it[0] }

    @ParameterizedTest
    @ValueSource(ints = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])
    fun `two PCs and two phones end up with identical records`(seed: Int) {
        val random = Random(seed.toLong())
        fun <T> pick(from: List<T>) = from[random.nextInt(from.size)]
        val all = listOf(OnPc(), OnPhone(), OnPhone(), OnPc())
        val clocks = LongArray(4)
        val names = listOf("Mix", "Ünïcode 音楽", "\"quotes\" \\ and\ttabs", "🎵", "\u007f\u2028")
        val liked = random.nextBoolean()
        val removed = ArrayList<Pair<String, String>>()
        repeat(150) {
            val i = random.nextInt(4)
            val l = all[i]
            clocks[i] = maxOf(0, clocks[i] + random.nextInt(250) - 50) // clocks drift and jump back
            l.setClock(clocks[i])
            val lists = playlists(l)
            val items = if (lists.isEmpty()) emptyList() else itemsOf(pick(lists))
            val action = random.nextInt(100)
            when {
                action < 10 || lists.isEmpty() -> l.edit("create_playlist", pick(names))
                action < 45 -> l.edit("add_to_playlist", pick(lists)[0], song(random.nextInt(30)))
                action < 53 -> if (items.isNotEmpty()) l.edit("move_item", pick(items), random.nextInt(6))
                action < 60 -> if (items.isNotEmpty()) pick(items).let { l.edit("remove_item", it); removed += "restore_item" to it }
                action < 64 -> pick(lists)[0].let { l.edit("delete_playlist", it); removed += "restore_playlist" to it as String }
                action < 66 -> l.edit("rename_playlist", pick(lists)[0], pick(names))
                action < 67 -> l.edit("exclude_playlist", pick(lists)[0], random.nextBoolean())
                action < 70 -> if (removed.isNotEmpty()) {
                    val (restore, id) = pick(removed)
                    if (records(l).keys.any { it.second == id }) l.edit(restore, id)
                }
                action < 80 -> (l.view().asObject()!!["tracks"] as List<*>).map { (it as List<*>)[0] as String }.let {
                    if (it.isEmpty()) return@let
                    if (action < 73) l.edit("remove_track", pick(it))
                    // Mostly one song, so that votes meet the limits in different orders.
                    else repeat(random.nextInt(12)) { _ -> l.edit("vote", if (action < 78) it[0] else pick(it), random.nextInt(6) == 0 != liked) }
                }
                else -> pull(l, pick(all - l))
            }
        }
        repeat(3) { for (a in all) for (b in all) if (a !== b) pull(a, b) }
        val expected = records(all[0])
        assertTrue(expected.size > 10)
        for (other in all.drop(1)) {
            assertEquals(expected, records(other))
            assertEquals(all[0].known(), other.known())
            // What each shows can differ: one keeps what another deleted.
        }
        for (l in all) assertEquals(emptyList<Any>(), l.changes(l.known())["records"]) // nothing left to send
        assertTrue(all[0].known()["vv"].asObject()!!.size <= 4) // nobody took this for a restore
    }

    @Test
    fun `both keep what the other deleted, in the same way`() {
        for ((keeper, remover) in listOf(OnPc() to OnPhone(), OnPhone() to OnPc())) {
            keeper.edit("add_track", song(1))
            val mix = keeper.edit("create_playlist", "Mix") as String
            keeper.edit("add_to_playlist", mix, song(1))
            pull(remover, keeper)
            remover.edit("remove_track", song(1).id)
            pull(keeper, remover)
            val other = keeper.edit("create_playlist", "Other") as String
            keeper.edit("add_to_playlist", other, song(1))
            pull(remover, keeper)
            fun songs(l: Library) = (l.view().asObject()!!["tracks"] as List<*>).size
            assertEquals(1 to 0, songs(keeper) to songs(remover))
            assertEquals(listOf(1L, 1L), playlists(keeper).map { it[2] })
            assertEquals(listOf(0L, 0L), playlists(remover).map { it[2] })
            keeper.edit("remove_track", song(1).id)
            pull(remover, keeper)
            assertEquals(0 to 0, songs(keeper) to songs(remover))
        }
    }

    /** What is alive and what it says, whatever each device shows. */
    private fun library(l: Library) = records(l).filterValues { r ->
        val seen = r["seen"].asObject()!!
        r["writes"].asObject()!!.any { (actor, n) -> (n as Long) > (seen[actor] as Long? ?: 0) }
    }.mapValues { it.value["fields"] }

    @Test
    fun `a backup file goes from one kind of device to the other`(@TempDir folder: File) {
        val pc = OnPc()
        val phone = Store(TestDatabase())
        val mine = phone.createPlaylist("Ünïcode 音楽 🎵")
        for (n in 1..4) phone.addToPlaylist(mine, song(n))
        phone.moveItem(phone.items(mine)[3].id, 0)
        phone.like(song(1).id)
        phone.dislike(song(2).id)
        val file = File(folder, "phone.json")
        file.outputStream().use(BackupFile(5, phone.backup(), mapOf("theme" to "ocean"))::write)
        assertEquals(listOf(4L, 1L, 4L, 2L), python.call("restore_file", "store" to pc.id, "path" to file.path))

        pc.edit("remove_track", song(1).id)
        pc.edit("rename_playlist", mine, "Newer name")
        val back = File(folder, "pc.json")
        python.call("backup_file", "store" to pc.id, "path" to back.path)
        val read = back.inputStream().use(BackupFile::read)
        assertEquals("pc", read.madeOn)
        assertEquals(3 to 1, read.songs to read.playlists)
        assertEquals(Restored(), phone.restore(read.records))
        assertEquals("Ünïcode 音楽 🎵", phone.playlists().single().name)
        val new = Store(TestDatabase())
        assertEquals(Restored(3, 1, 3, 2), new.restore(read.records))
        assertEquals("Newer name", new.playlists().single().name)
        assertEquals(listOf("Song 4", "Song 2", "Song 3"), new.items(mine).map { it.track.title })
    }

    /** A device whose library file can be closed, backed up and put back. */
    private inner class Device(private val folder: File, private val isPc: Boolean) {
        private var files = 0
        private val backups = ArrayList<String>()
        private var path = newPath()
        var library = open()
            private set

        private fun newPath() = File(folder, "$isPc-${System.identityHashCode(this)}-${files++}.db").path
        private fun open(): Library = if (isPc) OnPc(path) else OnPhone(path)

        fun backup() {
            newPath().let { library.backup(it); backups += it }
        }

        fun reopen() {
            library.close()
            library = open()
        }

        /** False if there is no backup yet. */
        fun restore(random: Random): Boolean {
            if (backups.isEmpty()) return false
            library.close()
            path = newPath()
            File(backups[random.nextInt(backups.size)]).copyTo(File(path))
            library = open()
            return true
        }
    }

    /** Records without what deleters knew of others: a recovery forgets some of that, harmlessly. */
    private fun comparable(l: Library) = records(l).mapValues { (_, r) ->
        val writes = r["writes"].asObject()!!
        r - "seen" + ("seen" to r["seen"].asObject()!!.filterKeys { it in writes })
    }

    /** Everything a person would miss: songs, likes, and playlists with their songs. */
    private fun alive(l: Library): Set<Any?> {
        val view = l.view().asObject()!!
        val votes = records(l).keys.filter { it.first == "vote" }
        val items = playlists(l).flatMap { p -> itemsOf(p) + p[0] }
        return ((view["tracks"] as List<*>).map { (it as List<*>)[0] } + votes + items).toSet()
    }

    @ParameterizedTest
    @CsvSource("true,false", "false,true", "false,false", "true,true")
    fun `restoring backups at random moments loses nothing that is there`(
        firstIsPc: Boolean, secondIsPc: Boolean, @TempDir folder: File,
    ) {
        for (seed in 1..RESTORE_SEEDS) {
            val random = Random(seed * 4L + (if (firstIsPc) 2 else 0) + if (secondIsPc) 1 else 0)
            val devices = listOf(Device(folder, firstIsPc), Device(folder, secondIsPc))
            val withRestores = seed % 4 != 0
            val withDeletions = seed % 2 != 0
            val what = "seed $seed, PCs $firstIsPc $secondIsPc"
            var restores = 0
            var songs = 0
            repeat(60) {
                val device = devices[random.nextInt(2)]
                val other = devices.first { it !== device }
                val l = device.library
                val tracks = (l.view().asObject()!!["tracks"] as List<*>).map { (it as List<*>)[0] as String }
                val lists = playlists(l)
                when (val action = random.nextInt(100)) {
                    in 0..29 -> l.edit("add_track", song(songs++))
                    in 30..34 -> l.edit("create_playlist", "P$songs")
                    in 35..49 -> if (lists.isNotEmpty()) l.edit("add_to_playlist", lists[random.nextInt(lists.size)][0], song(songs++))
                    in 50..57 -> if (tracks.isNotEmpty()) l.edit("vote", tracks[random.nextInt(tracks.size)], random.nextBoolean())
                    in 58..61 -> if (withDeletions && tracks.isNotEmpty()) l.edit("remove_track", tracks[random.nextInt(tracks.size)])
                    in 62..81 -> {
                        val before = alive(l) + alive(other.library)
                        pull(l, other.library)
                        if (!withDeletions) assertEquals(emptySet<Any?>(), before - alive(l), "$what, action $action")
                    }
                    in 82..88 -> device.backup()
                    in 89..93 -> device.reopen()
                    else -> if (withRestores && device.restore(random)) restores++
                }
            }
            val (a, b) = devices.map { it.library }
            val before = alive(a) + alive(b)
            repeat(2) { pull(a, b); pull(b, a) }
            assertEquals(library(a), library(b), what)
            assertEquals(comparable(a), comparable(b), what)
            assertEquals(a.known(), b.known(), what)
            if (!withDeletions) assertEquals(alive(a), alive(b), what)
            if (!withDeletions) assertEquals(a.view(), b.view(), what)
            if (!withDeletions) assertEquals(emptySet<Any?>(), before - alive(a), what)
            val actors = a.known()["vv"].asObject()!!.size
            assertTrue(actors <= 2 + restores, "$what: $actors actors after $restores restores")
            devices.forEach { it.library.close() }
        }
    }

    private companion object {
        const val RESTORE_SEEDS = 8
    }

    @Test
    fun `ranks are the same`() {
        val random = Random(7)
        val digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
        fun key(): String = buildString {
            repeat(random.nextInt(4)) { append(if (random.nextBoolean()) digits[random.nextInt(62)] else "0z"[random.nextInt(2)]) }
            append(digits[1 + random.nextInt(61)])
        }
        val pairs = List(5000) {
            val (a, b) = listOf(key(), key()).sorted()
            when {
                a == b || random.nextInt(10) == 0 -> listOf(a, null)
                random.nextInt(10) == 0 -> listOf(null, b)
                else -> listOf(a, b)
            }
        }
        assertEquals(python.call("ranks", "pairs" to pairs), pairs.map { (a, b) -> Rank.between(a, b) })
    }

    @Test
    fun `both accept and refuse the same records`() {
        fun record(
            kind: String = "\"track\"", id: String = "\"yt:x\"", fields: String = "{\"title\":\"x\"}",
            stamp: String = "[5,\"a\"]", writes: String = "{\"a\":1}",
        ) = """{"kind":$kind,"id":$id,"fields":$fields,"stamp":$stamp,"writes":$writes,"seen":{},"changes":{"a":1}}"""

        fun item(rank: String) = record("\"item\"", fields = """{"playlist_id":"p","track_id":"t","rank":$rank}""")
        fun vote(points: String) = record("\"vote\"", fields = """{"track_id":"t","points":$points}""")
        val emoji = "🎵"
        val good = listOf(
            record(),
            record(fields = "{}"),
            record(fields = """{"title":null,"new":{"deep":[1.50,-0,1e400,NaN,-Infinity,true]}}"""),
            record(fields = """{"duration_ms":123456789012345678901234567890}"""),
            record(fields = """{"artists":["\ud83c\udfb5",7]}"""),
            record(id = "\"${emoji.repeat(128)}\""),
            record(writes = "{\"${emoji.repeat(64)}\":0}"),
            record(writes = "{\"a\":${(1L shl 62) - 1}}"),
            record(stamp = "[0,\"\"]"),
            record(fields = """{"title":"${"x".repeat(16384 - 12)}"}"""),
            record(fields = """{"title":"${"\\u0001".repeat(2728)}"}"""),
            record(fields = """{"title":"${"\\u00e9".repeat(8186)}"}"""),
            record(fields = """{"title":"${"\\/\\n\\u007f".repeat(4093)}"}"""),
            item("\"V\""),
            record("\"playlist\"", fields = "{\"name\":\"\"}"), record("\"playlist\"", fields = "{\"excluded\":true}"),
            vote("100"), vote("-100"), vote("0"), vote("7,\"new\":1"),
        )
        val bad = listOf(
            "5", "[]", "{}", "", "{\"a\":1,}", "[1,]", "{'a':1}", "nul", record() + "x",
            record().replace("\"x\"", "\"a\tb\""),
            record(kind = "\"peer\""), record(kind = "[]"), record(id = "\"\""), record(id = "7"),
            record(id = "\"${emoji.repeat(129)}\""), record(id = "\"\\ud83c\""),
            record(fields = "[]"), record(fields = """{"title":5}"""), record(fields = """{"artists":"x"}"""),
            record(fields = """{"duration_ms":5.0}"""), record(fields = """{"duration_ms":1e3}"""),
            record(fields = """{"duration_ms":true}"""), record(fields = """{"duration_ms":01}"""),
            record(fields = """{"title":"${"x".repeat(16384 - 11)}"}"""),
            record(fields = """{"title":"${"\\u0001".repeat(2729)}"}"""),
            record(fields = """{"title":"${"\\u00e9".repeat(8187)}"}"""),
            record(fields = """{"title":"\ud83c"}"""),
            record(stamp = "[true,\"a\"]"), record(stamp = "[-1,\"a\"]"), record(stamp = "[1]"),
            record(stamp = "[1,\"a\",2]"), record(stamp = "[${1L shl 62},\"a\"]"), record(stamp = "[1.0,\"a\"]"),
            record(writes = "{\"a\":-1}"), record(writes = "{\"\":1}"), record(writes = "null"),
            record(writes = "{\"${emoji.repeat(65)}\":0}"), record(writes = "{\"a\":${1L shl 62}}"),
            record(writes = (0..256).joinToString(",", "{", "}") { "\"a$it\":1" }),
            record("\"playlist\"", fields = "{\"excluded\":1}"),
            vote("101"), vote("-101"), vote("null"), vote("true"), vote("1.0"), vote("\"1\""),
            record("\"vote\"", fields = """{"points":1}"""), record("\"vote\"", fields = """{"track_id":"","points":1}"""),
            item("\"\""), item("\"V0\""), item("\"é\""), item("null"),
        )
        val verdicts = (good + bad).map {
            try {
                Record.parse(Json.parse(it))
                true
            } catch (_: IllegalArgumentException) {
                false
            }
        }
        val fromPc = python.call("valid", "texts" to good + bad) as List<*>
        for ((i, text) in (good + bad).withIndex()) assertEquals(fromPc[i], verdicts[i], text.take(200))
        assertEquals(good.map { true } + bad.map { false }, verdicts)
    }

    @Test
    fun `text sorts in the same order as on the PC`() {
        // Kotlin's own comparison puts the emoji first.
        val sorted = listOf("", "a", "a\uffee", "a🎵", "b", "\ue000", "\uffee", "🎵", "🎵a", "🎶")
        assertEquals(sorted, sorted.shuffled(Random(3)).sortedWith(ByCodePoint))
    }
}
