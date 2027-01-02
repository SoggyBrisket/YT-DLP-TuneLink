package tunelink.core

import java.security.SecureRandom
import java.util.UUID

/**
 * This device's library. It can be changed while apart from the other device and merged later
 * without losing anything. The rules are in docs/data-model.md; the PC's twin is core/store.py.
 *
 * Safe to use from any thread. Every call reads or writes the disk, so keep it off Android's main
 * thread. Unknown ids throw [NoSuchElementException].
 */
class Store(private val db: Database, private val clock: () -> Long = System::currentTimeMillis) :
    AutoCloseable {
    private val lock = Any()
    private var inTransaction = false

    /** New each time the library is opened, so changes made after a restore look different. */
    private val mark = randomMark()

    /** Since it was opened: changes to details, which nobody waits for. */
    @Volatile
    var amendments = 0L
        private set

    init {
        transaction {
            when (val version = db.query("PRAGMA user_version") { it.long(0) }.single()) {
                0L -> {
                    SCHEMA.forEach { db.execute(it) }
                    db.execute("PRAGMA user_version=$SCHEMA_VERSION")
                    set("device_id", UUID.randomUUID().toString())
                    set("actor", newActor())
                    set("vv", emptyMap<String, Long>())
                    set("hlc", 0L)
                }
                SCHEMA_VERSION -> Unit
                else -> error("library was made by a different app version ($version)")
            }
            ADDITIONS.forEach { db.execute(it) }
        }
    }

    override fun close() = synchronized(lock) { db.close() }

    val deviceId: String get() = get("device_id") as String

    /** The person's switch for using Wi-Fi beside Bluetooth. On at first. Change it with WifiLinks. */
    internal var wifiAllowed: Boolean
        get() = query("SELECT value FROM meta WHERE key='wifi'") { it.string(0) }.firstOrNull() != "false"
        set(value) = transaction { set("wifi", value) }

    // --- library ---------------------------------------------------------------------------

    /** Does nothing if the track is already in the library. */
    fun addTrack(track: Track) = transaction {
        if (!isAlive(Record.TRACK, track.id)) write(Record.TRACK, track.id, track.toFields())
    }

    /**
     * Fills in details that a song in the library lacks. Never replaces any, and is not a use of the song:
     * a deletion made elsewhere still removes it. False if there was nothing to fill in.
     */
    fun amendTrack(found: Track): Boolean = transaction {
        val old = load(Record.TRACK, found.id)
        if (old == null || !old.isAlive) return@transaction false
        val new = found.toFields().filter { (name, value) -> !isMissing(value) && isMissing(old.fields[name]) }
        if (new.isEmpty()) return@transaction false
        val change = nextChange()
        val record = old.copy(
            fields = old.fields + new, hlc = nextHlc(), hlcActor = change.first, changes = old.changes + change,
        )
        record.check()
        save(record)
        amendments++
        true
    }

    private fun isMissing(value: Any?) = value == null || value == "" || value == 0L || value == emptyList<Any?>()

    /** A song of the library. */
    fun track(trackId: String): Track? =
        query("SELECT fields FROM records WHERE kind='track' AND id=? AND alive=1", trackId) {
            Track.fromFields(trackId, fields(it.string(0)))
        }.firstOrNull()

    fun tracks(): List<Track> = loadTracks(alive = true)

    /**
     * Removes the track from the library and every playlist. The audio file stays on the device.
     * Returns the playlist items it removed, so that [restoreTrack] can undo all of it.
     */
    fun removeTrack(trackId: String): List<String> = transaction {
        require(Record.TRACK, trackId)
        val items = db.query("SELECT id FROM records WHERE kind='item' AND alive=1 AND track_id=?", trackId) {
            it.string(0)
        }
        for (id in items) delete(Record.ITEM, id)
        delete(Record.TRACK, trackId)
        items
    }

    fun removedTracks(): List<Track> = loadTracks(alive = false)

    fun restoreTrack(trackId: String, items: List<String> = emptyList()) = transaction {
        touch(Record.TRACK, trackId)
        for (id in items) touch(Record.ITEM, id)
    }

    private fun loadTracks(alive: Boolean) =
        query("SELECT id, fields FROM records WHERE kind='track' AND alive=${alive.sql}") {
            Track.fromFields(it.string(0), fields(it.string(1)))
        }.sortedWith(compareBy<Track> { it.title.lowercase() }.thenBy(ByCodePoint) { it.id })

    // --- playlists -------------------------------------------------------------------------

    /** Returns the new playlist's id. A name needs 1 to 200 characters. */
    fun createPlaylist(name: String): String = transaction {
        UUID.randomUUID().toString().also { write(Record.PLAYLIST, it, mapOf("name" to cleanName(name))) }
    }

    fun renamePlaylist(playlistId: String, name: String) = transaction {
        require(Record.PLAYLIST, playlistId)
        write(Record.PLAYLIST, playlistId, mapOf("name" to cleanName(name)))
    }

    /** Keeps its songs out of what is picked from the whole library, or lets them in again. */
    fun excludePlaylist(playlistId: String, excluded: Boolean) = transaction {
        require(Record.PLAYLIST, playlistId)
        write(Record.PLAYLIST, playlistId, mapOf("excluded" to excluded))
    }

    /** The songs stay in the library, and [restorePlaylist] brings the playlist back whole. */
    fun deletePlaylist(playlistId: String) = transaction {
        require(Record.PLAYLIST, playlistId)
        delete(Record.PLAYLIST, playlistId)
    }

    fun restorePlaylist(playlistId: String) = transaction { touch(Record.PLAYLIST, playlistId) }

    fun playlists(): List<Playlist> = loadPlaylists(alive = true)

    fun removedPlaylists(): List<Playlist> = loadPlaylists(alive = false)

    private fun loadPlaylists(alive: Boolean) = query(
        "SELECT p.id, p.fields, (SELECT COUNT(*) FROM records i WHERE i.kind='item' AND i.alive=1" +
            " AND i.playlist_id=p.id AND EXISTS(SELECT 1 FROM records t WHERE t.kind='track' AND t.id=i.track_id" +
            " AND t.alive=1)) FROM records p WHERE p.kind='playlist' AND p.alive=${alive.sql}",
    ) {
        val fields = fields(it.string(1))
        val name = (fields["name"] as? String).orEmpty().ifEmpty { "Untitled" }
        Playlist(it.string(0), name, it.long(2).toInt(), fields["excluded"] == true)
    }.sortedWith(compareBy<Playlist> { it.name.lowercase() }.thenBy(ByCodePoint) { it.id })

    /** The playlist's songs, in order. */
    fun items(playlistId: String): List<PlaylistItem> = query(
        "SELECT i.id, i.fields, t.id, t.fields FROM records i JOIN records t ON t.kind='track'" +
            " AND t.id=i.track_id WHERE i.kind='item' AND i.alive=1 AND t.alive=1 AND i.playlist_id=?",
        playlistId,
    ) {
        val rank = fields(it.string(1))["rank"] as String
        PlaylistItem(it.string(0), playlistId, rank, Track.fromFields(it.string(2), fields(it.string(3))))
    }.sortedWith(compareBy<PlaylistItem> { it.rank }.thenBy(ByCodePoint) { it.id })

    /** Adds the song at the end, and to the library if it isn't there. Returns the item's id. */
    fun addToPlaylist(playlistId: String, track: Track): String = transaction {
        require(Record.PLAYLIST, playlistId)
        addTrack(track)
        val id = UUID.randomUUID().toString()
        putItem(id, playlistId, track.id, Rank.between(items(playlistId).lastOrNull()?.rank, null))
        id
    }

    fun removeItem(itemId: String) = transaction {
        require(Record.ITEM, itemId)
        delete(Record.ITEM, itemId)
    }

    fun restoreItem(itemId: String) = transaction {
        touch(Record.ITEM, itemId)
        touch(Record.TRACK, load(Record.ITEM, itemId)!!.fields["track_id"] as String)
    }

    /** Moves a song within its playlist. [newIndex] counts without the moved song itself. */
    fun moveItem(itemId: String, newIndex: Int) = transaction {
        require(Record.ITEM, itemId)
        val playlistId = load(Record.ITEM, itemId)!!.fields["playlist_id"] as String
        val (moving, others) = items(playlistId).partition { it.id == itemId }
        val moved = moving.firstOrNull() ?: throw NoSuchElementException(itemId)
        val index = newIndex.coerceIn(0, others.size)
        val before = others.getOrNull(index - 1)?.rank
        val after = others.getOrNull(index)?.rank
        if (before != null && after != null && before >= after) {
            // Both devices added at the same spot. Spread everything out once.
            var rank: String? = null
            for (item in others.take(index) + moved + others.drop(index)) {
                rank = Rank.between(rank, null)
                putItem(item.id, playlistId, item.track.id, rank)
            }
        } else {
            putItem(itemId, playlistId, moved.track.id, Rank.between(before, after))
        }
    }

    private fun putItem(id: String, playlistId: String, trackId: String, rank: String) {
        write(Record.ITEM, id, mapOf("playlist_id" to playlistId, "track_id" to trackId, "rank" to rank))
        touch(Record.PLAYLIST, playlistId)
        touch(Record.TRACK, trackId)
    }

    private fun cleanName(name: String): String {
        val clean = name.wellFormed().split(SPACES).filter { it.isNotEmpty() }.joinToString(" ")
        require(clean.characters in 1..200) { "a playlist name needs 1 to 200 characters" }
        return clean
    }

    // --- likes and dislikes ----------------------------------------------------------------

    /** Raises the song's score by 10, up to 100. Returns the new score. */
    fun like(trackId: String): Int = vote(trackId, Score.VOTE_POINTS)

    /** Lowers the song's score by 10, down to -100. Returns the new score. */
    fun dislike(trackId: String): Int = vote(trackId, -Score.VOTE_POINTS)

    /** From -100 to 100. A song without votes has 0. */
    fun score(trackId: String): Int =
        votes(" AND track_id=?", trackId).fold(0) { score, (_, points) -> Score.add(score, points) }

    /** The score of every song that has votes, by track id. All others have 0. */
    fun scores(): Map<String, Int> =
        votes("").groupingBy { it.first }.fold(0) { score, (_, points) -> Score.add(score, points) }

    private fun vote(trackId: String, points: Int): Int = transaction {
        require(Record.TRACK, trackId)
        val old = score(trackId)
        val new = Score.add(old, points)
        if (new != old) {
            val fields = mapOf("track_id" to trackId, "points" to points.toLong())
            write(Record.VOTE, UUID.randomUUID().toString(), fields)
        }
        new
    }

    /** Track id and points, oldest vote first: the order matters at the limits. */
    private fun votes(where: String, vararg values: Any): List<Pair<String, Int>> = query(
        "SELECT track_id, fields FROM records WHERE kind='vote' AND alive=1$where ORDER BY hlc, hlc_actor, id",
        *values,
    ) { it.string(0) to (fields(it.string(1))["points"] as Long).toInt() }

    // --- sync ------------------------------------------------------------------------------

    internal class Batch(val records: List<Record>, val known: Known)

    internal fun known(): Known = transaction {
        val vv = versionVector()
        val actor = get("actor") as String
        val own = markOf(vv[actor] ?: 0)
        Known(vv, if (own == null) otherMarks() else otherMarks() + (actor to own))
    }

    /** Records the peer lacks, and what the peer has after merging them. */
    internal fun changesSince(peer: Known): Batch = transaction {
        recoverIfRestored(peer)
        val records = db.query("SELECT $COLUMNS FROM records", read = ::record)
        Batch(records.filter { !peer.vv.covers(it.changes) }, known())
    }

    /**
     * If the peer knows changes of ours that we don't have, this library was put back from a backup.
     * Using the old numbers again would hide edits, so continue as a new actor, forget what we claimed to
     * have, and announce everything alive again. That may bring back a deleted song, never lose one.
     */
    private fun recoverIfRestored(peer: Known): Boolean {
        val old = get("actor") as String
        val n = peer.vv[old] ?: 0
        val mark = peer.marks[old]
        val isRestored = n > (versionVector()[old] ?: 0) || (n > 0 && mark != null && mark != markOf(n))
        if (!isRestored) return false
        val records = db.query("SELECT $COLUMNS FROM records", read = ::record)
        val changed = records.filter { old in it.writes || old in it.seen || old in it.changes }
        for (r in changed) save(r.copy(writes = r.writes - old, seen = r.seen - old, changes = r.changes - old))
        set("vv", versionVector() - old)
        set("actor", newActor())
        db.execute("DELETE FROM runs")
        for (r in records) if (r.isAlive) touch(r.kind, r.id)
        // The rest are deletions. Without this the peer would never hear of those made since the restore.
        for (r in changed) if (!r.isAlive) announce(r.kind, r.id)
        return true
    }

    /** The mark of this device's own change [n]. Null if it was made before there were marks. */
    private fun markOf(n: Long): String? =
        db.query("SELECT mark FROM runs WHERE first_seq<=? ORDER BY first_seq DESC LIMIT 1", n) { it.string(0) }
            .firstOrNull()

    /** The marks of the other actors' newest changes. This device's own come from the runs. */
    private fun otherMarks(): Map<String, String> =
        (db.query("SELECT value FROM meta WHERE key='marks'") { it.string(0) }.firstOrNull() ?: "{}")
            .let { Json.parse(it).asObject()!!.mapValues { (_, mark) -> mark as String } }

    /**
     * Counts as a use of everything in the library, so that deletions made elsewhere and not merged yet
     * can't remove any of it. For when the person says no to a [LargeRemoval]; then sync again.
     */
    fun keepEverything() = transaction {
        db.query("SELECT kind, id FROM records WHERE alive=1") { it.string(0) to it.string(1) }
            .forEach { (kind, id) -> touch(kind, id) }
    }

    /** Applies a complete batch from the peer's [changesSince]: all of it, or none of it. */
    internal fun merge(records: List<Record>, peer: Known, allowLargeRemoval: Boolean = false): Removals {
        if (!records.all { peer.vv.covers(it.changes) }) throw InvalidRecord("batch does not cover its own records")
        // Its own transaction: what it changes has to stay, although the batch is dropped.
        if (transaction { recoverIfRestored(peer) }) throw PullAgain()
        return transaction {
            val before = visible()
            var newest = get("hlc") as Long
            val deleted = ArrayList<Record>()
            for (incoming in records) {
                val mine = load(incoming.kind, incoming.id)
                val merged = incoming.mergedInto(mine)
                newest = maxOf(newest, merged.hlc)
                save(merged)
                if (mine?.isAlive == true && !merged.isAlive) deleted += merged
            }
            keepSongs(deleted)
            set("hlc", newest)
            val known = known().merge(peer)
            set("vv", known.vv)
            set("marks", known.marks - (get("actor") as String))
            val after = visible()
            val removals = Removals(
                tracks = (before.tracks - after.tracks.keys).values.toList(),
                playlists = (before.playlists - after.playlists.keys).values.toList(),
                items = (before.items - after.items).size,
            )
            if (removals.isLarge && !allowLargeRemoval) throw LargeRemoval(removals)
            removals
        }
    }

    /** Sync deletes no song. One deleted elsewhere stays here, in the playlists it was in. */
    private fun keepSongs(deleted: List<Record>) {
        val songs = deleted.filter { it.kind == Record.TRACK }.mapTo(HashSet()) { it.id }
        for (id in songs) hide(Record.TRACK, id, false)
        for (r in deleted) {
            if (r.kind == Record.ITEM && r.fields["track_id"] in songs) hide(r.kind, r.id, false)
        }
    }

    private class Visible(val tracks: Map<String, String>, val playlists: Map<String, String>, val items: Set<String>)

    private fun visible(): Visible {
        val playlists = playlists().associate { it.id to it.name }
        val items = db.query("SELECT id, playlist_id FROM records WHERE kind='item' AND alive=1") {
            it.string(0) to it.string(1)
        }
        return Visible(
            tracks().associate { it.id to it.title },
            playlists,
            items.filter { it.second in playlists }.mapTo(HashSet()) { it.first },
        )
    }

    // --- backup files ----------------------------------------------------------------------

    /** Everything in the library, for a [BackupFile]. Without the counting that belongs to sync. */
    fun backup(): List<Any?> = query("SELECT $COLUMNS FROM records WHERE alive=1 ORDER BY kind, id", read = ::record)
        .map { it.toJson() - listOf("writes", "seen", "changes") }

    /**
     * Brings back what [backup] had and the library lacks. Changes and removes nothing that is there. All of
     * it or nothing: one bad record throws [InvalidRecord]. The rules: docs/data-model.md, "Backup files".
     */
    fun restore(records: List<Any?>): Restored {
        val none = emptyMap<String, Any?>()
        // An item needs its playlist and its song, so those go first.
        val found = records.map { Record.parse(it.asObject()?.plus(mapOf("writes" to none, "seen" to none, "changes" to none))) }
            .sortedBy { KINDS.indexOf(it.kind) }
        return transaction {
            var newest = get("hlc") as Long
            val latest = maxOf(newest, clock() shl 16)
            val back = KINDS.associateWith { HashSet<String>() }
            val used = LinkedHashSet<Pair<String, String>>()
            for (r in found) {
                if (isAlive(r.kind, r.id)) continue
                if (r.kind == Record.ITEM) {
                    val of = listOf(
                        Record.PLAYLIST to r.fields["playlist_id"] as String, Record.TRACK to r.fields["track_id"] as String,
                    )
                    if (!of.all { (kind, id) -> isAlive(kind, id) }) continue
                    used += of
                }
                if (load(r.kind, r.id) != null) touch(r.kind, r.id)
                else {
                    // The old stamp, so that newer edits on other devices win.
                    val hlc = minOf(r.hlc, latest)
                    newest = maxOf(newest, hlc)
                    val change = mapOf(nextChange())
                    save(r.copy(hlc = hlc, writes = change, changes = change))
                }
                back.getValue(r.kind) += r.id
            }
            for ((kind, id) in used) if (id !in back.getValue(kind)) touch(kind, id)
            set("hlc", newest)
            val (tracks, playlists, items, votes) = KINDS.map { back.getValue(it).size }
            Restored(tracks, playlists, items, votes)
        }
    }

    // --- this device only: audio files and paired devices ----------------------------------

    fun setFile(f: AudioFile) = transaction {
        db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)", f.trackId, f.path, f.size, f.sha256, f.mime)
    }

    fun file(trackId: String): AudioFile? =
        query("SELECT * FROM files WHERE track_id=?", trackId, read = ::audioFile).firstOrNull()

    fun files(): List<AudioFile> = query("SELECT * FROM files ORDER BY track_id", read = ::audioFile)

    private fun audioFile(r: Database.Row) =
        AudioFile(r.string(0), r.string(1), r.long(2), r.string(3), r.string(4))

    // Covers and lyrics are kept here for the same reason as audio: docs/data-model.md.

    /** Grows whenever a cover or lyrics are added. */
    fun extrasRev(): Long =
        query("SELECT value FROM meta WHERE key='extras_rev'") { it.string(0) }.firstOrNull()?.toLong() ?: 0

    private fun nextRev(): Long = (extrasRev() + 1).also { set("extras_rev", it) }

    internal fun setCover(c: CoverFile) = transaction {
        db.execute(
            "INSERT OR REPLACE INTO covers VALUES (?,?,?,?,?,?)",
            c.trackId, c.path, c.size, c.sha256, c.mime, nextRev(),
        )
    }

    internal fun cover(trackId: String): CoverFile? =
        query("SELECT * FROM covers WHERE track_id=?", trackId, read = ::coverFile).firstOrNull()

    /** The songs of an album share one picture. */
    internal fun coverByHash(sha256: String): CoverFile? =
        query("SELECT * FROM covers WHERE sha256=? LIMIT 1", sha256, read = ::coverFile).firstOrNull()

    internal fun covers(): List<CoverFile> = query("SELECT * FROM covers", read = ::coverFile)

    /**
     * Forgets the covers of songs that never were in the library, have no audio here and aren't in [keep].
     * They can be looked for again.
     */
    internal fun dropCovers(keep: Set<String>) = transaction {
        val loose = db.query(
            "SELECT track_id FROM covers WHERE track_id LIKE 'yt:%'" +
                " AND track_id NOT IN (SELECT id FROM records WHERE kind='track')" +
                " AND track_id NOT IN (SELECT track_id FROM files)",
        ) { it.string(0) }.filter { it !in keep }
        for (id in loose) {
            db.execute("DELETE FROM covers WHERE track_id=?", id)
            db.execute("DELETE FROM looked WHERE track_id=? AND what='cover'", id)
        }
        loose.isNotEmpty()
    }

    private fun coverFile(r: Database.Row) =
        CoverFile(r.string(0), r.string(1), r.long(2), r.string(3), r.string(4))

    fun setLyrics(trackId: String, lyrics: Lyrics) = transaction {
        db.execute(
            "INSERT OR REPLACE INTO lyrics VALUES (?,?,?,?,?)",
            trackId, lyrics.text, lyrics.timed.sql, lyrics.source, nextRev(),
        )
    }

    fun lyrics(trackId: String): Lyrics? =
        query("SELECT text, timed, source FROM lyrics WHERE track_id=?", trackId) {
            Lyrics(it.string(0), it.long(1) != 0L, it.string(2))
        }.firstOrNull()

    /** [lines] has one for each of the lyrics, empty where there was nothing to translate. */
    fun setTranslation(trackId: String, language: String, lyrics: Lyrics, lines: List<String>) = transaction {
        db.execute(
            "INSERT OR REPLACE INTO translations VALUES (?,?,?,?)",
            trackId, language, lyrics.mark, lines.joinToString("\n"),
        )
    }

    fun translation(trackId: String, language: String, lyrics: Lyrics): List<String>? =
        query("SELECT text FROM translations WHERE track_id=? AND language=? AND mark=?", trackId, language, lyrics.mark) {
            it.string(0).split('\n')
        }.firstOrNull()

    /** [Lyrics.kind] by track id, of those added after that [extrasRev]. */
    internal fun lyricsKinds(after: Long = 0): Map<String, String> =
        query("SELECT track_id, timed FROM lyrics WHERE rev>?", after) {
            it.string(0) to if (it.long(1) != 0L) Lyrics.TIMED else Lyrics.PLAIN
        }.toMap()

    fun songsWithLyrics(): Set<String> = lyricsKinds().keys

    /** Those can follow the song. */
    fun songsWithTimedLyrics(): Set<String> = lyricsKinds().filterValues { it == Lyrics.TIMED }.keys

    /** Covers and lyrics that were added after that [extrasRev], and what it is now. */
    internal fun extrasAfter(rev: Long): Pair<List<Extra>, Long> = transaction {
        val covers = db.query("SELECT * FROM covers WHERE rev>?", rev, read = ::coverFile).associateBy { it.trackId }
        val lyrics = lyricsKinds(rev)
        (covers.keys + lyrics.keys).sorted().map { Extra(it, covers[it], lyrics[it]) } to extrasRev()
    }

    /** Remembers that the web was asked, so that it isn't asked again every day. */
    fun setLooked(trackId: String, what: Set<String>) = transaction {
        for (name in what) db.execute("INSERT OR REPLACE INTO looked VALUES (?,?,?)", trackId, name, clock())
    }

    /** Track id and what was looked for, not longer ago than that. */
    fun looked(maxAgeMs: Long): Set<Pair<String, String>> =
        query("SELECT track_id, what FROM looked WHERE at>?", clock() - maxAgeMs) {
            it.string(0) to it.string(1)
        }.toSet()

    fun forgetLooked(what: String) = transaction { db.execute("DELETE FROM looked WHERE what=?", what) }

    /** Once: up to 0.13 the search ended with lyrics that have no times. */
    fun lookForTimes() = transaction {
        if (query("SELECT 1 FROM meta WHERE key='looked_for_times'") { it.long(0) }.isEmpty()) {
            db.execute("DELETE FROM looked WHERE what='lyrics' AND track_id IN (SELECT track_id FROM lyrics WHERE timed=0)")
            set("looked_for_times", 1L)
        }
    }

    /** Devices this one is paired with, oldest first. */
    fun peers(): List<Peer> = query("SELECT * FROM peers ORDER BY paired_at") {
        Peer(it.bytes(0), it.string(1), it.string(2), it.long(3))
    }

    internal fun addPeer(peer: Peer) = transaction {
        // Pairing a device again replaces its old key.
        db.execute("DELETE FROM peers WHERE device_id=?", peer.deviceId)
        db.execute(
            "INSERT OR REPLACE INTO peers VALUES (?,?,?,?)",
            peer.publicKey, peer.deviceId, peer.name, peer.pairedAtSeconds,
        )
    }

    /** Forgets a paired device. While connected to it, use LinkSession.unpair(), which also tells it. */
    fun removePeer(peer: Peer) = transaction { db.execute("DELETE FROM peers WHERE static_key=?", peer.publicKey) }

    // --- plumbing --------------------------------------------------------------------------

    private fun <T> transaction(block: () -> T): T = synchronized(lock) {
        if (inTransaction) return block()
        inTransaction = true
        try {
            db.transaction(block)
        } finally {
            inTransaction = false
        }
    }

    private fun <T> query(sql: String, vararg values: Any, read: (Database.Row) -> T): List<T> =
        synchronized(lock) { db.query(sql, *values, read = read) }

    private fun get(key: String): Any? =
        Json.parse(query("SELECT value FROM meta WHERE key=?", key) { it.string(0) }.single())

    private fun set(key: String, value: Any) =
        db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", key, Json.write(value))

    private fun versionVector(): VersionVector = versionVector(get("vv"))

    /** The next change number of this device's actor, already counted in the version vector. */
    private fun nextChange(): Pair<String, Long> {
        val actor = get("actor") as String
        val vv = versionVector()
        val seq = (vv[actor] ?: 0) + 1
        // The first change since the library was opened starts a run.
        if (markOf(seq) != mark) db.execute("INSERT INTO runs VALUES (?,?)", seq, mark)
        set("vv", vv + (actor to seq))
        return actor to seq
    }

    private fun nextHlc(): Long {
        // Wall-clock milliseconds plus a counter that never goes back, even if the clock does.
        val hlc = maxOf(get("hlc") as Long + 1, clock() shl 16)
        set("hlc", hlc)
        return hlc
    }

    private fun write(kind: String, id: String, fields: Map<String, Any?>) {
        val old = load(kind, id)
        val change = nextChange()
        val record = Record(
            kind, id,
            old?.fields.orEmpty() + fields, // keep fields that a newer app version added
            nextHlc(), change.first,
            old?.writes.orEmpty() + change, old?.seen.orEmpty(), old?.changes.orEmpty() + change,
        )
        record.check()
        save(record)
    }

    /** Counts as a use of the record, so a deletion made elsewhere can't remove it unseen. */
    private fun touch(kind: String, id: String) {
        val old = load(kind, id) ?: throw NoSuchElementException(id)
        // Kept after a deletion elsewhere: a use here must not bring it back over there.
        if (!old.isAlive && isKept(kind, id)) return hide(kind, id, false)
        val change = nextChange()
        save(old.copy(writes = old.writes + change, changes = old.changes + change))
    }

    /** Has the record sent again as it is. */
    private fun announce(kind: String, id: String) {
        val old = load(kind, id) ?: throw NoSuchElementException(id)
        save(old.copy(changes = old.changes + nextChange()))
    }

    private fun delete(kind: String, id: String) {
        val old = load(kind, id) ?: throw NoSuchElementException(id)
        // Already deleted elsewhere and only kept here, so there is nobody to tell.
        if (!old.isAlive && isKept(kind, id)) return hide(kind, id, true)
        val change = nextChange()
        save(old.copy(changes = old.changes + change, seen = old.seen.max(versionVector())))
    }

    private fun isKept(kind: String, id: String) =
        db.query("SELECT 1 FROM kept WHERE kind=? AND id=?", kind, id) {}.isNotEmpty()

    /** Shows a kept record here, or takes it out of view here. Nothing of this is synced. */
    private fun hide(kind: String, id: String, hidden: Boolean) {
        db.execute("INSERT OR REPLACE INTO kept VALUES (?,?,?)", kind, id, hidden.sql)
        db.execute("UPDATE records SET alive=? WHERE kind=? AND id=?", (!hidden).sql, kind, id)
    }

    /** "alive" in the table means shown here: alive everywhere, or kept. */
    private fun isAlive(kind: String, id: String) =
        db.query("SELECT 1 FROM records WHERE kind=? AND id=? AND alive=1", kind, id) {}.isNotEmpty()

    private fun require(kind: String, id: String) {
        if (!isAlive(kind, id)) throw NoSuchElementException(id)
    }

    private fun load(kind: String, id: String): Record? =
        db.query("SELECT $COLUMNS FROM records WHERE kind=? AND id=?", kind, id, read = ::record).firstOrNull()

    private fun save(r: Record) {
        if (r.isAlive) db.execute("DELETE FROM kept WHERE kind=? AND id=?", r.kind, r.id)
        val isShown = r.isAlive ||
            db.query("SELECT 1 FROM kept WHERE kind=? AND id=? AND hidden=0", r.kind, r.id) {}.isNotEmpty()
        insert(r, isShown)
    }

    private fun insert(r: Record, isShown: Boolean) = db.execute(
        "INSERT OR REPLACE INTO records ($COLUMNS,alive,playlist_id,track_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        r.kind, r.id, Json.write(r.fields), r.hlc, r.hlcActor,
        Json.write(r.writes), Json.write(r.seen), Json.write(r.changes), isShown.sql,
        if (r.kind == Record.ITEM) r.fields["playlist_id"] as String else "",
        if (r.kind == Record.ITEM || r.kind == Record.VOTE) r.fields["track_id"] as String else "",
    )

    private fun record(r: Database.Row) = Record(
        r.string(0), r.string(1), fields(r.string(2)), r.long(3), r.string(4),
        versionVector(Json.parse(r.string(5))),
        versionVector(Json.parse(r.string(6))),
        versionVector(Json.parse(r.string(7))),
    )

    private companion object {
        const val SCHEMA_VERSION = 1L
        const val COLUMNS = "kind,id,fields,hlc,hlc_actor,writes,seen,changes"
        val KINDS = listOf(Record.TRACK, Record.PLAYLIST, Record.ITEM, Record.VOTE)
        val SPACES = Regex("[\\s\\p{Z}\\u001c-\\u001f\\u0085]+")

        // Android 8 has SQLite 3.18, so no generated columns, JSON functions or upserts.
        val SCHEMA = listOf(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
            "CREATE TABLE records (kind TEXT NOT NULL, id TEXT NOT NULL, fields TEXT NOT NULL," +
                " hlc INTEGER NOT NULL, hlc_actor TEXT NOT NULL, writes TEXT NOT NULL, seen TEXT NOT NULL," +
                " changes TEXT NOT NULL, alive INTEGER NOT NULL, playlist_id TEXT NOT NULL," +
                " track_id TEXT NOT NULL, PRIMARY KEY (kind, id))",
            "CREATE INDEX records_playlist ON records(playlist_id) WHERE kind='item'",
            "CREATE INDEX records_track ON records(track_id) WHERE kind='item'",
            "CREATE INDEX records_vote ON records(track_id) WHERE kind='vote'",
            "CREATE TABLE files (track_id TEXT PRIMARY KEY, path TEXT NOT NULL, size INTEGER NOT NULL," +
                " sha256 TEXT NOT NULL, mime TEXT NOT NULL)",
            "CREATE TABLE peers (static_key BLOB PRIMARY KEY, device_id TEXT NOT NULL, name TEXT NOT NULL," +
                " paired_at INTEGER NOT NULL)",
        )

        /** Since later versions. Tables that an older app doesn't know don't disturb it. */
        val ADDITIONS = listOf(
            // Deleted elsewhere, and kept on this device. hidden: then deleted here too.
            "CREATE TABLE IF NOT EXISTS kept (kind TEXT NOT NULL, id TEXT NOT NULL, hidden INTEGER NOT NULL," +
                " PRIMARY KEY (kind, id))",
            // A library from before starts with no runs.
            "CREATE TABLE IF NOT EXISTS runs (first_seq INTEGER PRIMARY KEY, mark TEXT NOT NULL)",
            // Beside the songs, on this device only. rev grows with every change.
            "CREATE TABLE IF NOT EXISTS covers (track_id TEXT PRIMARY KEY, path TEXT NOT NULL," +
                " size INTEGER NOT NULL, sha256 TEXT NOT NULL, mime TEXT NOT NULL, rev INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS lyrics (track_id TEXT PRIMARY KEY, text TEXT NOT NULL," +
                " timed INTEGER NOT NULL, source TEXT NOT NULL, rev INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS looked (track_id TEXT NOT NULL, what TEXT NOT NULL," +
                " at INTEGER NOT NULL, PRIMARY KEY (track_id, what))",
            // mark says which words were translated: Lyrics.mark.
            "CREATE TABLE IF NOT EXISTS translations (track_id TEXT NOT NULL, language TEXT NOT NULL," +
                " mark TEXT NOT NULL, text TEXT NOT NULL, PRIMARY KEY (track_id, language))",
        )

        val Boolean.sql: Long get() = if (this) 1 else 0

        fun randomMark() =
            ByteArray(8).also { SecureRandom().nextBytes(it) }.joinToString("") { "%02x".format(it) }

        fun newActor() = UUID.randomUUID().toString().replace("-", "")

        fun fields(json: String): Map<String, Any?> = Json.parse(json).asObject()!!
    }
}

/** The peer's changes would remove a lot. Nothing was applied: ask the person. */
class LargeRemoval(val removals: Removals) : Exception("sync would remove many songs or playlists")

/**
 * This library turned out to be an old backup, so the batch was cut short. Nothing was applied;
 * ask again with what is now [Store.known].
 */
internal class PullAgain : Exception()
