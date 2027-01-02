package tunelink

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import tunelink.media.Translations
import tunelink.play.PlayedSongs

/** Small values kept on this phone. Android's SharedPreferences in the app, a map in tests. */
interface KeyValues {
    operator fun get(key: String): String?
    operator fun set(key: String, value: String?)
}

/** What the person chose on this phone. The Wi-Fi switch is in WifiLinks, beside what it switches. */
class Settings(private val values: KeyValues) {
    inner class Choice<T>(private val key: String, private val read: (String?) -> T, private val write: (T) -> String) {
        private val now = MutableStateFlow(read(values[key]))
        val state: StateFlow<T> = now.asStateFlow()

        fun set(value: T) {
            values[key] = write(value)
            now.value = value
        }

        /** What the person chose, as text, or null if they never did. */
        internal val chosen: String? get() = values[key]

        /** False, and nothing changes, if there is a choice already or [text] isn't one. */
        internal fun restore(text: String): Boolean {
            if (values[key] != null || write(read(text)) != text) return false
            set(read(text))
            return true
        }
    }

    private fun switch(key: String, first: Boolean) =
        Choice(key, { it?.toBooleanStrictOrNull() ?: first }, Boolean::toString)

    /** The id of a theme. The screens know which there are. */
    val theme = Choice("theme", { it ?: "system" }, { it })

    /** For App.recent: one track id on each line. */
    internal val recent = Choice("recent", { it ?: "" }, { it })

    /** For App.searches: one search on each line. */
    internal val searches = Choice("searches", { it ?: "" }, { it })

    /** Songs that aren't on this phone are played from YouTube when it is their turn, not skipped. */
    val downloadInTurn = switch("download-in-turn", true)

    /** While the first song loads, a saved one plays. */
    val fillWaits = switch("fill-waits", true)

    /** Play all songs about equally loud. */
    val evenVolume = switch("even-volume", true)

    /** The person has read that songs they play aren't saved. */
    internal val knowsAboutSaving = switch("knows-about-saving", false)

    /** Ask lrclib.net for lyrics that YouTube Music doesn't have. Change it with Extras.setLrclib. */
    val lrclib = switch("lrclib", true)

    /** The Translate button above the lyrics stays as it was left. */
    val translateLyrics = switch("translate-lyrics", false)

    /** One of Translations.LANGUAGES, or empty for the phone's own. */
    val translateTo = Choice("translate-to", { it?.takeIf(Translations.LANGUAGES::containsKey) ?: "" }, { it })

    /** Use the YouTube sign-in for a song that YouTube doesn't give to guests. */
    val accountForSongs = switch("account-for-songs", true)

    /** How many songs an hour may do that. From 10 to 100, as in tunelink/media/fetch.py. */
    val accountSongsAnHour = Choice("account-songs-an-hour", { it?.toIntOrNull()?.coerceIn(10, 100) ?: 30 }, Int::toString)

    /** The same as one number: 0 when the account isn't used for songs. */
    val accountLimit: Int get() = if (accountForSongs.state.value) accountSongsAnHour.state.value else 0

    /** How many songs that were played without being saved stay on the phone. Change it with App.keepPlayed. */
    val playedSongs = Choice("played-songs", { PlayedSongs.checked(it?.toIntOrNull()) }, Int::toString)

    /** How many bytes of pictures from the web to keep, or 0 for no limit. */
    val pictureSpace = Choice("picture-space", { it?.toLongOrNull()?.takeIf { n -> n == 0L || n >= 100_000_000 } ?: 1_000_000_000 }, Long::toString)

    /** Copy songs from the PC by itself while connected. On at first. */
    val copyFromPc = switch("copy-from-pc", true)

    /** Hand a Bluetooth headset from one device to another. */
    val headset = switch("headset", false)

    /** The Bluetooth address of the one that was moved or chosen last, or empty. */
    val headsetChosen = Choice("headset-chosen", { it ?: "" }, { it })

    /** Keep trying to reach paired PCs. */
    val stayConnected = switch("stay-connected", true)

    /** Ask GitHub now and then whether there is a newer version of the app. */
    val lookForUpdates = switch("look-for-updates", true)

    /** For Updates: when it last asked, what it found, and the version whose notice was put away. */
    internal val updateChecked = Choice("update-checked", { it?.toLongOrNull() ?: 0 }, Long::toString)
    internal val updateFound = Choice("update-found", { it ?: "" }, { it })
    val updateLater = Choice("update-later", { it ?: "" }, { it })

    /** What goes into a backup file. Not the Wi-Fi switch, searches or anything about a PC. */
    private val inBackup = mapOf(
        "theme" to theme, "download-in-turn" to downloadInTurn, "fill-waits" to fillWaits,
        "even-volume" to evenVolume, "played-songs" to playedSongs, "lrclib" to lrclib,
        "translate-lyrics" to translateLyrics, "translate-to" to translateTo,
        "account-for-songs" to accountForSongs, "account-songs-an-hour" to accountSongsAnHour,
        "picture-space" to pictureSpace, "copy-from-pc" to copyFromPc, "stay-connected" to stayConnected,
        "look-for-updates" to lookForUpdates,
    )

    fun backup(): Map<String, String> = inBackup.mapNotNull { (name, c) -> c.chosen?.let { name to it } }.toMap()

    /** Only where nothing was chosen on this phone yet. Returns how many that were. */
    fun restore(saved: Map<String, Any?>): Int =
        inBackup.count { (name, c) -> (saved[name] as? String)?.let(c::restore) == true }

    /** The Bluetooth address of a paired PC, by its device id. */
    fun addressOf(deviceId: String): String? = values["address-$deviceId"]

    fun setAddress(deviceId: String, address: String?) {
        values["address-$deviceId"] = address
    }

    /** Where a paired PC listens on the home network, from its pairing code. */
    fun networkOf(deviceId: String): List<String> = values["network-$deviceId"].orEmpty().split(',').filter { it.isNotEmpty() }

    fun setNetwork(deviceId: String, addresses: List<String>) {
        values["network-$deviceId"] = addresses.joinToString(",").ifEmpty { null }
    }
}
