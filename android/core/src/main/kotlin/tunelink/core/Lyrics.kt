package tunelink.core

import java.security.MessageDigest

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

    /**
     * Changes with the words, not with their times. A translation belongs to it. The number in front makes all
     * translations anew: those of 0.14.0 lacked lines.
     */
    val mark: String get() =
        MessageDigest.getInstance("SHA-256").digest(("2\n" + lines().joinToString("\n") { it.words }).toByteArray())
            .joinToString("") { "%02x".format(it) }

    /**
     * Surely English, so that a translation to English isn't offered. When in doubt, no. Has to agree with
     * `is_english` in the PC's lyrics.py.
     */
    val isEnglish: Boolean get() {
        val said = lines().joinToString("\n") { it.words }.lowercase().replace('\u2019', '\'')
        if (said.count { it.isLetter() && it > '\u024f' } * 50 > said.count { it.isLetter() }) return false
        val words = WORD.findAll(said).map { it.value }.toList()
        return words.count { it in ENGLISH } > ENGLISH_SHARE * words.size
    }

    internal val kind: String get() = if (timed) TIMED else PLAIN

    companion object {
        internal const val TIMED = "timed"
        internal const val PLAIN = "plain"
        private const val MAX_BYTES = 20 * 1024 // with its escapes, this still fits in one message
        private const val MAX_SOURCE = 100
        private const val ENGLISH_SHARE = 0.25
        private val WORD = Regex("[a-z]+(?:'[a-z]+)?")
        private val ENGLISH = (
            "the you your and that this is it it's i'm i'll i've my of for with what when where just know don't can't are " +
                "was were be been have has but they we we're you're not from all like got never there how would could " +
                "will out up if she he her his"
            ).split(' ').toSet()
        private val STAMP = Regex("\\[([0-9]{2,3}):([0-5][0-9])\\.([0-9]{2})\\](.*)", RegexOption.DOT_MATCHES_ALL)
    }
}
