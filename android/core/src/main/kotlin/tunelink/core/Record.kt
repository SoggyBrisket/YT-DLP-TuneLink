package tunelink.core

/** One synced thing: a track, a playlist, a song's place in a playlist, or a like or dislike. */
internal data class Record(
    val kind: String,
    val id: String,
    val fields: Map<String, Any?>,
    val hlc: Long,
    val hlcActor: String,
    val writes: VersionVector,
    val seen: VersionVector,
    val changes: VersionVector,
) {
    /** Alive if some write was not seen by whoever deleted it. */
    val isAlive: Boolean get() = !seen.covers(writes)

    fun toJson(): Map<String, Any?> = mapOf(
        "kind" to kind,
        "id" to id,
        "fields" to fields,
        "stamp" to listOf(hlc, hlcActor),
        "writes" to writes,
        "seen" to seen,
        "changes" to changes,
    )

    fun mergedInto(mine: Record?): Record {
        if (mine == null) return this
        val order = compareValuesBy(mine, this) { it.hlc }
        val mineIsNewer = order > 0 || (order == 0 && ByCodePoint.compare(mine.hlcActor, hlcActor) > 0)
        val newest = if (mineIsNewer) mine else this
        return Record(
            kind, id, newest.fields, newest.hlc, newest.hlcActor,
            writes.max(mine.writes), seen.max(mine.seen), changes.max(mine.changes),
        )
    }

    companion object {
        const val TRACK = "track"
        const val PLAYLIST = "playlist"
        const val ITEM = "item"
        const val VOTE = "vote"
        const val MAX_FIELDS_BYTES = 16 * 1024

        /**
         * Checks what a peer sent, even a paired one. This has to accept and refuse the same things
         * as the PC (`_validated` in store.py): one record it refuses stops the whole sync.
         */
        fun parse(value: Any?): Record {
            val r = value.asObject() ?: invalid("record is not an object")
            val stamp = r["stamp"] as? List<*>
            val hlc = stamp?.getOrNull(0)
            val actor = stamp?.getOrNull(1)
            if (stamp?.size != 2 || hlc !is Long || hlc !in 0 until MAX_NUMBER || actor !is String) {
                invalid("bad stamp")
            }
            return Record(
                kind = r["kind"] as? String ?: invalid("bad record kind"),
                id = r["id"] as? String ?: invalid("bad record id"),
                fields = r["fields"].asObject() ?: invalid("bad fields"),
                hlc = hlc,
                hlcActor = actor,
                writes = versionVector(r["writes"]),
                seen = versionVector(r["seen"]),
                changes = versionVector(r["changes"]),
            ).also { it.check() }
        }
    }

    /** Also applied to this device's own edits, so it never writes what the PC would refuse. */
    fun check() {
        if (id.isEmpty() || id.characters > 128) invalid("bad record id")
        if (Json.write(fields).toByteArray().size > MAX_FIELDS_BYTES) invalid("record is too large")
        when (kind) {
            TRACK -> {
                for (name in listOf("title", "album", "thumbnail_url")) optional(name) { it is String }
                optional("artists") { it is List<*> }
                for (name in listOf("duration_ms", "year")) {
                    optional(name) { it is Long || (it is JsonNumber && WHOLE.matches(it.text)) }
                }
            }
            PLAYLIST -> {
                optional("name") { it is String }
                optional("excluded") { it is Boolean }
            }
            ITEM -> {
                for (name in listOf("playlist_id", "track_id", "rank")) {
                    if ((fields[name] as? String).isNullOrEmpty()) invalid("bad $name")
                }
                if (!Rank.isValid(fields["rank"] as String)) invalid("bad rank")
            }
            VOTE -> {
                if ((fields["track_id"] as? String).isNullOrEmpty()) invalid("bad track_id")
                val points = fields["points"]
                if (points !is Long || points !in Score.LOWEST..Score.HIGHEST) invalid("bad points")
            }
            else -> invalid("bad record kind")
        }
    }

    private fun optional(name: String, isRight: (Any) -> Boolean) {
        val value = fields[name]
        if (value != null && !isRight(value)) invalid("bad $name")
    }
}

/** A peer sent something that is not a valid library record. Nothing was applied. */
class InvalidRecord(message: String) : IllegalArgumentException(message)

private const val MAX_NUMBER = 1L shl 62
private val WHOLE = Regex("-?[0-9]+")

private fun invalid(message: String): Nothing = throw InvalidRecord(message)

@Suppress("UNCHECKED_CAST") // Json only makes maps with text keys.
internal fun Any?.asObject(): Map<String, Any?>? = this as? Map<String, Any?>

internal fun versionVector(value: Any?): VersionVector {
    val map = value.asObject()
    if (map == null || map.size > 256) invalid("bad version vector")
    return map.mapValues { (actor, n) ->
        if (actor.isEmpty() || actor.characters > 64) invalid("bad version vector key")
        if (n !is Long || n !in 0 until MAX_NUMBER) invalid("bad version vector value")
        n
    }
}

/**
 * What a library has: its version vector, and for each entry the mark of the change it names, where
 * known. The marks show when a library was put back from a backup. See docs/data-model.md.
 */
internal data class Known(val vv: VersionVector, val marks: Map<String, String> = emptyMap()) {
    fun merge(other: Known): Known {
        val merged = HashMap<String, String>()
        for (actor in vv.keys + other.vv.keys) {
            val mine = vv[actor] ?: 0
            val theirs = other.vv[actor] ?: 0
            val mark = when {
                mine > theirs -> marks[actor]
                theirs > mine -> other.marks[actor]
                else -> marks[actor] ?: other.marks[actor]
            }
            if (mark != null) merged[actor] = mark
        }
        return Known(vv.max(other.vv), merged)
    }

    companion object {
        private val MARK = Regex("[0-9a-f]{16}")

        /** Checks what a peer sent. An older version of the app sends no marks. */
        fun parse(vv: Any?, marks: Any?): Known {
            val checked = versionVector(vv)
            if (marks == null) return Known(checked)
            val given = marks.asObject() ?: invalid("bad marks")
            return Known(
                checked,
                given.mapValues { (actor, mark) ->
                    if (actor !in checked || mark !is String || !MARK.matches(mark)) invalid("bad mark")
                    mark
                },
            )
        }
    }
}

internal fun VersionVector.covers(other: VersionVector) = other.all { (actor, n) -> (this[actor] ?: 0) >= n }

internal fun VersionVector.max(other: VersionVector): VersionVector =
    toMutableMap().also { for ((actor, n) in other) it[actor] = maxOf(it[actor] ?: 0, n) }
