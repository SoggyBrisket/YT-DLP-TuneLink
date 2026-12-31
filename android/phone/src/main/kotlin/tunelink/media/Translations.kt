package tunelink.media

import java.util.Locale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import tunelink.core.Lyrics
import tunelink.core.Store

/** The lyrics in the person's language, line by line. Made once for a song, then kept with it. */
class Translations(private val store: Store, private val youtube: YouTube) {
    /** Null if this song wasn't translated to that language yet. */
    suspend fun kept(trackId: String, lyrics: Lyrics, to: String): List<String>? =
        withContext(Dispatchers.IO) { store.translation(trackId, to, lyrics) }

    /** The same after asking Google. It goes on when the lyrics are closed. Throws [MediaFailed]. */
    suspend fun make(trackId: String, lyrics: Lyrics, to: String): List<String> = withContext(NonCancellable + Dispatchers.IO) {
        youtube.translate(lyrics.lines().map { it.words }, to).also { store.setTranslation(trackId, to, lyrics, it) }
    }

    companion object {
        fun isOffered(lyrics: Lyrics, to: String) = !(to == "en" && lyrics.isEnglish)

        /** [chosen], or else the system's language, or else English. Like `checked_language` in the PC's translate.py. */
        fun language(chosen: String, system: Locale = Locale.getDefault()): String {
            if (chosen in LANGUAGES) return chosen
            val code = when (val own = system.language) {
                "zh" -> if (system.script == "Hant" || system.country in setOf("TW", "HK", "MO")) "zh-TW" else "zh-CN"
                "he" -> "iw"
                "nb", "nn" -> "no"
                "fil" -> "tl"
                "in" -> "id"
                else -> own
            }
            return if (code in LANGUAGES) code else "en"
        }

        /** The same as in the PC's translate.py: Google's codes, and each language in its own words. */
        val LANGUAGES = linkedMapOf(
            "en" to "English", "ar" to "العربية", "id" to "Bahasa Indonesia", "bg" to "Български", "cs" to "Čeština",
            "da" to "Dansk", "de" to "Deutsch", "el" to "Ελληνικά", "es" to "Español", "tl" to "Filipino",
            "fr" to "Français", "iw" to "עברית", "hi" to "हिन्दी", "hr" to "Hrvatski", "it" to "Italiano",
            "ja" to "日本語", "ko" to "한국어", "hu" to "Magyar", "nl" to "Nederlands", "no" to "Norsk",
            "pl" to "Polski", "pt" to "Português", "ro" to "Română", "ru" to "Русский", "fi" to "Suomi",
            "sv" to "Svenska", "vi" to "Tiếng Việt", "tr" to "Türkçe", "uk" to "Українська",
            "zh-CN" to "简体中文", "zh-TW" to "繁體中文",
        )
    }
}
