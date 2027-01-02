package tunelink.watch

import java.text.Normalizer
import tunelink.LibraryView
import tunelink.core.Track
import tunelink.play.Place
import tunelink.play.Repeat

/** What the person can say to the watch, in English. */
sealed interface Spoken {
    data object Resume : Spoken
    data object Pause : Spoken
    data object Next : Spoken
    data object Previous : Spoken
    data object Like : Spoken
    data object Dislike : Spoken
    data object Save : Spoken
    data class Smart(val isOn: Boolean) : Spoken
    data class Again(val repeat: Repeat) : Spoken
    data class Louder(val isLouder: Boolean) : Spoken

    /** "play" and then a name. [only] if they said what kind of thing it is. */
    data class PlayNamed(val name: String, val only: Only? = null) : Spoken

    enum class Only { SONG, ARTIST, ALBUM, PLAYLIST }

    /** The phone's answer. [number] tells two of the same words apart. */
    data class Answer(val number: Int, val text: String)

    companion object {
        private val APP = Regex(" (on|in|with|using) (tune ?link|toon ?link)$")
        private val SMART = setOf("smart shuffle", "shuffle", "shuffle my music", "shuffle my library", "shuffle everything", "play something", "play music", "play some music", "play my music", "play my library", "play everything")

        /** Null if it is none of these. */
        fun from(words: String): Spoken? {
            var said = words.trim().lowercase().trimEnd('.', '!', '?').replace(Regex("\\s+"), " ")
            said = said.replace(APP, "").removePrefix("please ").removeSuffix(" please")
            return when (said) {
                "play", "resume", "continue", "go", "unpause" -> Resume
                "pause", "stop", "pause music", "pause the music", "stop the music", "stop playing" -> Pause
                "next", "skip", "next song", "skip song", "skip this", "skip this song", "next one" -> Next
                "previous", "back", "go back", "previous song", "last song" -> Previous
                "like", "like it", "like this", "like this song", "thumbs up" -> Like
                "dislike", "dislike it", "dislike this", "dislike this song", "thumbs down" -> Dislike
                "save", "save it", "save this", "save this song" -> Save
                in SMART -> Smart(true)
                "shuffle on", "smart shuffle on" -> Smart(true)
                "shuffle off", "smart shuffle off", "stop shuffling" -> Smart(false)
                "repeat", "repeat this", "repeat this song", "repeat song" -> Again(Repeat.ONE)
                "repeat all", "repeat the queue" -> Again(Repeat.ALL)
                "repeat off", "stop repeating" -> Again(Repeat.OFF)
                "louder", "volume up", "turn it up" -> Louder(true)
                "quieter", "softer", "volume down", "turn it down" -> Louder(false)
                else -> named(said)
            }
        }

        private fun named(said: String): PlayNamed? {
            if (!said.startsWith("play ")) return null
            var name = said.removePrefix("play ")
            var only: Only? = null
            val starts = listOf(
                "the playlist " to Only.PLAYLIST, "my playlist " to Only.PLAYLIST, "playlist " to Only.PLAYLIST,
                "the album " to Only.ALBUM, "album " to Only.ALBUM,
                "the song " to Only.SONG, "song " to Only.SONG,
                "songs by " to Only.ARTIST, "music by " to Only.ARTIST, "something by " to Only.ARTIST, "the artist " to Only.ARTIST,
            )
            starts.firstOrNull { name.startsWith(it.first) }?.let { name = name.removePrefix(it.first); only = it.second }
            if (only == null && name.endsWith(" playlist")) {
                name = name.removeSuffix(" playlist").removePrefix("my ").removePrefix("the ")
                only = Only.PLAYLIST
            }
            return if (name.isBlank()) null else PlayNamed(name, only)
        }
    }
}

/** What of the library a name stands for, and how to say it. */
class FoundMusic(val tracks: List<Track>, val index: Int, val place: Place, val said: String, val isShuffled: Boolean = false)

/** Speech comes without accents or signs, so names are compared without them. */
private fun plain(text: String) = Normalizer.normalize(text.lowercase().replace("&", " and "), Normalizer.Form.NFD)
    .replace(Regex("\\p{M}|['’]"), "").replace(Regex("[^\\p{L}\\p{N}]+"), " ").trim()

/** Null if the library has nothing of that name. Songs at -100 only play when they are asked for by name. */
fun find(library: LibraryView, asked: Spoken.PlayNamed): FoundMusic? {
    val name = plain(asked.name)
    if (name.isEmpty()) return null
    fun wants(only: Spoken.Only) = asked.only == null || asked.only == only
    fun playlist(matches: (String) -> Boolean) = library.playlists.firstOrNull { matches(plain(it.name)) }?.let { list ->
        val songs = library.songs(list.id)
        if (songs.isEmpty()) null else FoundMusic(songs, 0, Place(list.id, list.name), "the playlist ${list.name}", isShuffled = true)
    }
    fun song(title: String, artist: String? = null): FoundMusic? {
        val hits = library.tracks.filter { t -> plain(t.title) == title && (artist == null || t.artists.any { plain(it) == artist }) }
        val best = hits.maxByOrNull { library.score(it.id) } ?: return null
        return FoundMusic(library.tracks, library.tracks.indexOf(best), Place.LIBRARY, best.title + best.artists.firstOrNull()?.let { " by $it" }.orEmpty())
    }
    fun group(songs: List<Track>, called: String): FoundMusic? {
        val wanted = songs.filter { library.score(it.id) > -100 }
        return if (wanted.isEmpty()) null else FoundMusic(wanted, 0, Place(null, called, wanted), called)
    }
    fun artist(): FoundMusic? {
        val songs = library.tracks.filter { t -> t.artists.any { plain(it) == name } }
        return group(songs, songs.firstOrNull()?.artists?.first { plain(it) == name } ?: return null)
    }
    fun album(): FoundMusic? {
        val songs = library.tracks.filter { plain(it.album.orEmpty()) == name }
        return group(songs, songs.firstOrNull()?.album ?: return null)
    }
    if (wants(Spoken.Only.PLAYLIST)) playlist { it == name }?.let { return it }
    if (wants(Spoken.Only.SONG)) {
        song(name)?.let { return it }
        // "Paper Lanterns by Mira Vale". A title may have "by" in it, so the last one counts.
        val by = name.lastIndexOf(" by ")
        if (by > 0) song(name.take(by), name.substring(by + 4))?.let { return it }
    }
    if (wants(Spoken.Only.ARTIST)) artist()?.let { return it }
    if (wants(Spoken.Only.ALBUM)) album()?.let { return it }
    // A part of a playlist's name is enough, if they said that it is one.
    return if (asked.only == Spoken.Only.PLAYLIST) playlist { " $name " in " $it " } else null
}
