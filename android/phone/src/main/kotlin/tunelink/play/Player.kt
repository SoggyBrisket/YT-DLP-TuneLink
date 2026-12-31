package tunelink.play

import kotlinx.coroutines.flow.StateFlow
import tunelink.core.Track

/**
 * Where songs come from: a playlist of ours, the library if both are null, or [tracks] from a page on the web.
 * People try out several songs of a search, and play other lists through.
 */
data class Place(val playlistId: String?, val name: String, val tracks: List<Track>? = null, val isSearch: Boolean = false) {
    companion object {
        val LIBRARY = Place(null, "Library")
    }
}

enum class Repeat { OFF, ALL, ONE }

/** What is heard until a song starts. */
enum class Meanwhile { NOTHING, THIS_SONG, SAVED_SONG }

/** A song that starts as soon as it can. */
data class Coming(val track: Track, val meanwhile: Meanwhile)

data class PlayerState(
    val queue: List<Track> = emptyList(),
    val index: Int = -1,
    val isPlaying: Boolean = false,
    /** Wants to play, but the song isn't there yet. */
    val isWaiting: Boolean = false,
    val durationMs: Long = 0,
    val repeat: Repeat = Repeat.OFF,
    /** Where the songs come from, for the person and for smart shuffle. */
    val place: Place = Place.LIBRARY,
    /** Smart shuffle draws the songs from [place]. */
    val isSmart: Boolean = false,
    /** Why the last song could not be played, for the person. */
    val problem: String? = null,
    /** A song that is on its way, and not the one that plays, unless there is silence. */
    val coming: Coming? = null,
) {
    val track: Track? get() = queue.getOrNull(index)
}

/** The music player, as the screens see it. Call it on the main thread. */
interface Player {
    val state: StateFlow<PlayerState>

    /** Where the playing song is now. Changes all the time, so ask when drawing. */
    val positionMs: Long

    /** Plays that song and then the rest of the list. Ends smart shuffle. */
    fun play(tracks: List<Track>, index: Int, place: Place)

    /** Starts smart shuffle, or draws another song if it already runs there. */
    fun playSmart(place: Place)

    /** Switches smart shuffle on or off from the next song on. */
    fun toggleSmart()

    /** A like or dislike counts from the next song on. */
    fun scoresChanged()
    fun playNext(track: Track)
    fun addToQueue(track: Track)
    fun jumpTo(index: Int)
    fun removeAt(index: Int)
    fun toggle()

    /** Silence, also from a song that is still on its way. Can be called on any thread. */
    fun pause()

    /** Stops when this song ends, and then calls [then]. Null takes that back. */
    fun stopAtEnd(then: (() -> Unit)?)
    fun next()
    fun previous()
    fun seekTo(positionMs: Long)

    /** Doesn't wait for [PlayerState.coming] any more. */
    fun stopWaiting()
    fun setRepeat(repeat: Repeat)
}
