package tunelink.core

/** The words of a song, as both devices store and send them: docs/data-model.md. */
data class Lyrics(
    /** If [timed], each line starts with its time: `[mm:ss.cc]`. */
    val text: String,
    val timed: Boolean = false,
    /** Who wrote them down, to show below them. */
    val source: String = "",
) {
    /** [startMs] is null if the lyrics have no times. */
    data class Line(val startMs: Long?, val words: String)

    fun lines(): List<Line> =
        if (!timed) text.split('\n').map { Line(null, it) }
        else text.split('\n').mapNotNull { line ->
            STAMP.matchEntire(line)?.groupValues?.let { (_, minutes, seconds, hundredths, words) ->
                Line(minutes.toLong() * 60_000 + seconds.toLong() * 1000 + hundredths.toLong() * 10, words.trim())
            }
        }

    /**
     * Null if there are no words in it, or it breaks the limits. For whatever comes from outside. Has to
     * agree with `checked` in the PC's lyrics.py.
     */
    fun checked(): Lyrics? = takeIf {
        (text + source).none { it.isISOControl() && it != '\n' } && '\n' !in source &&
            text.toByteArray().size <= MAX_BYTES && source.characters <= MAX_SOURCE &&
            lines().any { it.words.isNotBlank() }
    }

    internal val kind: String get() = if (timed) TIMED else PLAIN

    companion object {
        internal const val TIMED = "timed"
        internal const val PLAIN = "plain"
        private const val MAX_BYTES = 20 * 1024 // with its escapes, this still fits in one message
        private const val MAX_SOURCE = 100
        private val STAMP = Regex("\\[([0-9]{2,3}):([0-5][0-9])\\.([0-9]{2})\\](.*)", RegexOption.DOT_MATCHES_ALL)
    }
}
