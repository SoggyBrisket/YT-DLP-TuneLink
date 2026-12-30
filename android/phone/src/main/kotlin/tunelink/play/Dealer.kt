package tunelink.play

import tunelink.core.SmartShuffle
import tunelink.core.Track

/**
 * Smart shuffle for a player that wants to know the next song early, so that there is no gap. One song
 * is drawn ahead. A like or dislike draws it again, so that the vote counts from the next song on.
 *
 * Every call may read the disk.
 */
class Dealer(
    private val shuffle: SmartShuffle,
    /** The songs of a place that can be played now. */
    private val playable: (Place) -> List<Track>,
) {
    @Volatile var place: Place? = null
        private set

    /** The first song, or null if nothing there can be played. */
    fun start(place: Place): Track? = draw(place)?.also { this.place = place }

    /** Draws from there from the next song on. */
    fun goOn(place: Place) {
        this.place = place
    }

    /** The person chose songs themselves. */
    fun stop() {
        place = null
    }

    /** The song that follows [after]. */
    fun next(after: String? = null): Track? = place?.let { draw(it, after) }

    /** Any of these, whatever plays. */
    fun any(songs: List<Track>): Track? = songs.associateBy { it.id }.let { all -> shuffle.next(all.keys)?.let(all::get) }

    /** Tell it about every song that starts, however it was chosen. */
    fun played(trackId: String) = shuffle.played(trackId)

    private fun draw(from: Place, after: String? = null): Track? {
        val songs = playable(from).associateBy { it.id }
        return shuffle.next(songs.keys, after)?.let(songs::get)
    }
}
