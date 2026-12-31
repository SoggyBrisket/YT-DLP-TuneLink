package tunelink.core

/** Newest change known from each actor. See docs/data-model.md. */
typealias VersionVector = Map<String, Long>

data class Track(
    /** `yt:<video id>` or `file:<sha256>`. */
    val id: String,
    val title: String,
    val artists: List<String> = emptyList(),
    val album: String? = null,
    val durationMs: Long? = null,
    val thumbnailUrl: String? = null,
    val year: Int? = null,
) {
    /** Null unless this is a well-formed YouTube track. Safe to put in a URL. */
    val videoId: String?
        get() = id.removePrefix("yt:").takeIf { id.startsWith("yt:") && VIDEO_ID.matches(it) }

    internal fun toFields(): Map<String, Any?> = listOfNotNull(
        "title" to title.wellFormed(),
        "artists" to artists.map { it.wellFormed() },
        "album" to album?.wellFormed(),
        "duration_ms" to durationMs,
        "thumbnail_url" to thumbnailUrl?.wellFormed(),
        year?.let { "year" to it.toLong() },
    ).toMap()

    companion object {
        private val VIDEO_ID = Regex("[A-Za-z0-9_-]{11}")

        fun youtubeId(videoId: String): String {
            require(VIDEO_ID.matches(videoId)) { "not a YouTube video id" }
            return "yt:$videoId"
        }

        internal fun fromFields(id: String, f: Map<String, Any?>) = Track(
            id = id,
            title = (f["title"] as? String)?.ifEmpty { null } ?: id,
            artists = (f["artists"] as? List<*>).orEmpty().map { it as? String ?: Json.write(it) },
            album = f["album"] as? String,
            durationMs = f["duration_ms"] as? Long,
            thumbnailUrl = f["thumbnail_url"] as? String,
            year = (f["year"] as? Long)?.takeIf { it in 1..9999 }?.toInt(),
        )
    }
}

data class Playlist(
    val id: String,
    val name: String,
    val trackCount: Int,
    /** Its songs stay out of what is picked from the whole library. */
    val isExcluded: Boolean = false,
)

/** One song in one playlist. The same song can be in a playlist twice, as two items. */
data class PlaylistItem(val id: String, val playlistId: String, val rank: String, val track: Track)

/** Audio on a device. Never synced as a record: each device lists its own. */
data class AudioFile(
    val trackId: String,
    /** File name inside this device's audio folder. Empty for a file on the other device. */
    val path: String,
    val size: Long,
    val sha256: String,
    val mime: String,
)

/** A song's picture on a device. Like audio, each device lists its own. */
data class CoverFile(
    val trackId: String,
    /** File name inside this device's cover folder. Empty for one on the other device. */
    val path: String,
    val size: Long,
    val sha256: String,
    val mime: String,
)

/** What a device has beside a song's audio. [lyrics] is the kind: timed or plain. */
internal data class Extra(val trackId: String, val cover: CoverFile? = null, val lyrics: String? = null)

/** What a sync took out of view on this device, or would have. Titles and names, to show. */
data class Removals(val tracks: List<String>, val playlists: List<String>, val items: Int) {
    val isLarge: Boolean get() = tracks.size >= 20 || playlists.size >= 3 || items >= 50
}

/** How much a backup brought back. */
data class Restored(val tracks: Int = 0, val playlists: Int = 0, val items: Int = 0, val votes: Int = 0)

class Peer(val publicKey: ByteArray, val deviceId: String, val name: String, val pairedAtSeconds: Long) {
    override fun equals(other: Any?) = other is Peer && publicKey.contentEquals(other.publicKey) &&
        deviceId == other.deviceId && name == other.name && pairedAtSeconds == other.pairedAtSeconds

    override fun hashCode() = publicKey.contentHashCode()

    override fun toString() = "Peer(name=$name, deviceId=$deviceId)"
}
