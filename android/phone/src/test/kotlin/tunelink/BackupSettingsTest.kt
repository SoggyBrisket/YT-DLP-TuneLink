package tunelink

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class BackupSettingsTest {
    @Test fun `settings come back only where nothing was chosen`() {
        val old = testSettings()
        assertEquals(emptyMap<String, String>(), old.backup())
        old.theme.set("ocean")
        old.fillWaits.set(false)
        old.accountSongsAnHour.set(60)
        old.evenVolume.set(false)
        old.playedSongs.set(40)
        old.setAddress("some-pc", "00:11")
        old.searches.set("private words")
        val saved = old.backup()
        val chosen = mapOf(
            "theme" to "ocean", "fill-waits" to "false", "account-songs-an-hour" to "60",
            "even-volume" to "false", "played-songs" to "40",
        )
        assertEquals(chosen, saved)
        val new = testSettings()
        new.theme.set("plum")
        assertEquals(4, new.restore(saved))
        assertEquals("plum", new.theme.state.value)
        assertEquals(false, new.fillWaits.state.value)
        assertEquals(60, new.accountSongsAnHour.state.value)
        assertEquals(false, new.evenVolume.state.value)
        assertEquals(40, new.playedSongs.state.value)
    }

    @Test fun `a file can't set anything else`() {
        val settings = testSettings()
        val bad = mapOf(
            "lrclib" to "maybe", "account-songs-an-hour" to "5000", "picture-space" to "-1", "fill-waits" to false,
            "searches" to "x", "address-some-pc" to "00:11", "stay-connected" to null,
            "even-volume" to "yes", "played-songs" to "5000",
        )
        assertEquals(0, settings.restore(bad))
        assertEquals(emptyMap<String, String>(), settings.backup())
        assertEquals("", settings.searches.state.value)
        assertEquals(null, settings.addressOf("some-pc"))
    }
}
