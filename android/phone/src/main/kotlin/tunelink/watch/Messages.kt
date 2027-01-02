package tunelink.watch

import tunelink.core.Json
import tunelink.core.JsonException
import tunelink.core.Lyrics
import tunelink.play.Repeat
import tunelink.update.Step
import tunelink.update.numbers

/** What the watch and the phone tell each other: docs/watch.md. Both sides must know the same words. */
object Paths {
    /** Watch to phone. */
    const val HELLO = "/tunelink/hello"
    const val BYE = "/tunelink/bye"
    const val DO = "/tunelink/do"
    const val WORDS = "/tunelink/words"
    const val PICTURE = "/tunelink/picture"
    const val SAY = "/tunelink/say"
    const val VERSION = "/tunelink/version"

    /** Phone to watch. */
    const val NOW = "/tunelink/now"
    const val LYRICS = "/tunelink/lyrics"
    const val COVER = "/tunelink/cover"
    const val SAID = "/tunelink/said"
    const val UPDATE = "/tunelink/update"

    /** Both ways, for [tunelink.headset.HeadsetDesk]: docs/headset.md. */
    const val HEADSET = "/tunelink/headset"
}

data class Node(val id: String, val name: String)

/** Carries small messages between the watch and the phone. */
interface Line {
    /** The devices that can be reached now, the nearest first. Null if this device has no such connection at all. */
    suspend fun nodes(): List<Node>?

    /** False if it surely didn't arrive. */
    suspend fun send(node: String, path: String, data: ByteArray): Boolean
}

data class Song(
    val id: String,
    val title: String,
    val artist: String,
    val score: Int,
    /** It is only on the phone for a while: show Save instead of the score. */
    val isUnsaved: Boolean,
    /** Changes with the lyrics. Null if there are none. */
    val words: Long?,
    /** Which cover it has: songs with the same one have the same number. Null if there is none. */
    val cover: Long? = null,
)

/** Something that plays: the phone, or a PC that is linked to it. */
data class Player(val id: String, val name: String) {
    val isPhone: Boolean get() = id == PHONE

    companion object {
        const val PHONE = "phone"
    }
}

/** All that the watch shows, except the lyrics. */
data class Now(
    val song: Song? = null,
    val isPlaying: Boolean = false,
    /** Wants to play, but the song isn't there yet. */
    val isWaiting: Boolean = false,
    /** When it was sent. */
    val positionMs: Long = 0,
    val durationMs: Long = 0,
    val repeat: Repeat = Repeat.OFF,
    val isSmart: Boolean = false,
    /** The title of the song after this one. */
    val next: String? = null,
    val volume: Int = 0,
    val loudest: Int = 1,
    /** The id of the phone's theme. */
    val theme: String = "",
    /** What the buttons are for. Null if there is only the phone. */
    val player: Player? = null,
    /** What the watch could change to. */
    val others: List<Player> = emptyList(),
    /** [player] can't be reached any more. */
    val isGone: Boolean = false,
    /** A podcast episode on a PC: it has no score or lyrics, and previous and next skip in it. */
    val isEpisode: Boolean = false,
) {
    fun toBytes(): ByteArray = bytes(
        "song" to song?.let {
            mapOf(
                "id" to it.id, "title" to it.title.take(MAX_TEXT), "artist" to it.artist.take(MAX_TEXT),
                "score" to it.score, "unsaved" to it.isUnsaved, "words" to it.words,
                "cover" to it.cover,
            )
        },
        "playing" to isPlaying, "waiting" to isWaiting, "position" to positionMs, "duration" to durationMs,
        "repeat" to repeat.name.lowercase(), "smart" to isSmart, "next" to next?.take(MAX_TEXT),
        "volume" to volume, "loudest" to loudest, "theme" to theme,
        "player" to player?.toFields(), "others" to others.map { it.toFields() }, "gone" to isGone,
        "kind" to if (isEpisode) EPISODE else "song",
    )

    private fun Player.toFields() = mapOf("id" to id, "name" to name)

    companion object {
        private const val MAX_TEXT = 200
        private const val EPISODE = "episode"

        fun from(data: ByteArray): Now? = fields(data)?.let(::from)

        /** Also from a PC, which says it with the same names. */
        fun from(f: Map<*, *>): Now? {
            val song = f.map("song")?.let { s ->
                Song(
                    s.text("id") ?: return null, s.text("title").orEmpty(), s.text("artist").orEmpty(),
                    s.number("score", 0).coerceIn(-100, 100).toInt(), s["unsaved"] == true, s["words"] as? Long,
                    s["cover"] as? Long,
                )
            }
            val loudest = f.number("loudest", 1).coerceIn(1, 10_000).toInt()
            return Now(
                song, f["playing"] == true, f["waiting"] == true,
                f.number("position", 0).coerceAtLeast(0), f.number("duration", 0).coerceAtLeast(0),
                Repeat.entries.find { it.name.lowercase() == f["repeat"] } ?: Repeat.OFF, f["smart"] == true,
                f.text("next"), f.number("volume", 0).coerceIn(0, loudest.toLong()).toInt(), loudest,
                f.text("theme").orEmpty(), player(f["player"]),
                (f["others"] as? List<*>).orEmpty().mapNotNull(::player), f["gone"] == true, f["kind"] == EPISODE,
            )
        }

        private fun player(value: Any?): Player? = (value as? Map<*, *>)?.let {
            Player(it.text("id") ?: return null, it.text("name").orEmpty())
        }
    }
}

/** What a button on the watch does. The names go over the air, so they never change. */
enum class Act { PLAY, PAUSE, NEXT, PREVIOUS, LIKE, DISLIKE, SAVE, SMART, REPEAT, VOLUME, SEEK, PLAYER }

/**
 * [songId] is the song that the watch showed, and [player] the id of the device, so that a late press never
 * counts for the next one. For [Act.PLAYER] it is the device to change to.
 */
data class Press(val act: Act, val songId: String? = null, val value: Long = 0, val player: String? = null) {
    fun toBytes(): ByteArray = bytes("act" to act.name.lowercase(), "song" to songId, "value" to value, "player" to player)

    companion object {
        /** Null for anything that this version doesn't know. */
        fun from(data: ByteArray): Press? = fields(data)?.let { f ->
            Act.entries.find { it.name.lowercase() == f["act"] }?.let { Press(it, f.text("song"), f.number("value", 0), f.text("player")) }
        }
    }
}

/** The lyrics of one song, or null if it has none. */
data class Words(val songId: String, val lyrics: Lyrics?) {
    fun toBytes(): ByteArray = bytes(
        "song" to songId, "text" to lyrics?.text, "timed" to (lyrics?.timed == true), "source" to lyrics?.source,
    )

    companion object {
        fun from(data: ByteArray): Words? = fields(data)?.let { f ->
            val text = f.text("text")
            Words(f.text("song") ?: return null, text?.let { Lyrics(it, f["timed"] == true, f.text("source").orEmpty()).checked() })
        }
    }
}

/** The small picture with this [number], as a JPEG. Empty if the phone couldn't get it. */
class Cover(val number: Long, val jpeg: ByteArray) {
    fun toBytes(): ByteArray = "$number\n".toByteArray() + jpeg

    companion object {
        /** Play services carry a little more than this in one message. */
        const val MAX_BYTES = 80_000

        fun from(data: ByteArray): Cover? {
            val end = data.indexOf('\n'.code.toByte())
            if (end !in 1..20 || data.size - end > MAX_BYTES + 1) return null
            val number = String(data, 0, end, Charsets.US_ASCII).toLongOrNull() ?: return null
            return Cover(number, data.copyOfRange(end + 1, data.size))
        }
    }
}

/** What the phone wants to hear about the watch app's version. With [isGo] the watch also updates itself. */
data class UpdateAsk(val isGo: Boolean) {
    fun toBytes(): ByteArray = bytes("go" to isGo)

    companion object {
        fun from(data: ByteArray): UpdateAsk? = fields(data)?.let { UpdateAsk(it["go"] == true) }
    }
}

/** The version of the watch app, and how far its update is. */
data class WatchVersion(
    val version: String,
    /** A newer one that the watch knows of. */
    val newer: String? = null,
    val step: Step = Step.NONE,
    val bytes: Long = 0,
    val total: Long = 0,
    /** What went wrong, for the person. */
    val problem: String? = null,
) {
    fun toBytes(): ByteArray = bytes(
        "version" to version, "newer" to newer, "step" to step.name.lowercase(), "bytes" to bytes, "total" to total, "problem" to problem,
    )

    companion object {
        fun from(data: ByteArray): WatchVersion? = fields(data)?.let { f ->
            val version = f.text("version")?.takeIf { numbers(it) != null } ?: return null
            val total = f.number("total", 0).coerceAtLeast(0)
            WatchVersion(
                version, f.text("newer")?.takeIf { numbers(it) != null }, Step.entries.find { it.name.lowercase() == f["step"] } ?: Step.NONE,
                f.number("bytes", 0).coerceIn(0, total), total, f.text("problem"),
            )
        }
    }
}

private fun bytes(vararg fields: Pair<String, Any?>) = Json.write(mapOf(*fields)).toByteArray()

private fun fields(data: ByteArray): Map<*, *>? = try {
    Json.parse(data.toString(Charsets.UTF_8)) as? Map<*, *>
} catch (_: JsonException) {
    null
}

private fun Map<*, *>.map(key: String) = get(key) as? Map<*, *>
private fun Map<*, *>.text(key: String) = get(key) as? String
private fun Map<*, *>.number(key: String, other: Long) = get(key) as? Long ?: other
