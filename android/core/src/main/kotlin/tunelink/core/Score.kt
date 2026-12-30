package tunelink.core

import java.util.Random
import kotlin.math.pow

/** The arithmetic of song scores and smart shuffle. The rules are in docs/data-model.md. */
internal object Score {
    const val LOWEST = -100
    const val HIGHEST = 100
    const val VOTE_POINTS = 10
    const val MAX_RECENT = 25
    private const val DOUBLES_EVERY = 25.0 // points that make a song twice as likely

    fun add(score: Int, points: Int) = (score + points).coerceIn(LOWEST, HIGHEST)

    /** The next song, or null if there is none. [recent] has the newest last; [r] is in 0 until 1. */
    fun pick(scores: Map<String, Int>, recent: List<String>, r: Double): String? {
        var songs = scores.filterValues { it > LOWEST }.keys.sortedWith(ByCodePoint)
        if (songs.size > 1) {
            val skip = recent.takeLast(minOf(MAX_RECENT, maxOf(1, songs.size / 3))).toSet()
            songs = songs.filter { it !in skip }
        }
        val weights = songs.map { 2.0.pow(scores.getValue(it) / DOUBLES_EVERY) }
        val target = r * weights.sum()
        var running = 0.0
        for ((song, weight) in songs.zip(weights)) {
            running += weight
            if (running > target) return song
        }
        return songs.lastOrNull() // only through rounding
    }
}

/**
 * Plays liked songs more often and disliked ones less. Scores are read again for each song, so a like
 * counts from the next one on. Keep one for as long as the app runs.
 */
class SmartShuffle(private val store: Store, private val random: Random = Random()) {
    private val recent = ArrayDeque<String>()

    /** Tell it about every song that starts playing, however it was chosen, so it won't repeat soon. */
    @Synchronized
    fun played(trackId: String) {
        recent += trackId
        if (recent.size > Score.MAX_RECENT) recent.removeAt(0)
    }

    /**
     * Draws the next song from [playable]: the track ids in the chosen library or playlist that can be
     * played right now. Null if there are none, or if all of them are at the lowest score. [after] is the song that
     * plays before it, in case played() hasn't been told yet.
     */
    @Synchronized
    fun next(playable: Collection<String>, after: String? = null): String? {
        val scores = store.scores()
        val lately = if (after == null || after == recent.lastOrNull()) recent else recent + after
        return Score.pick(playable.associateWith { scores[it] ?: 0 }, lately, random.nextDouble())
    }
}
