package tunelink

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test
import tunelink.core.Playlist
import tunelink.core.PlaylistItem
import tunelink.core.Track
import tunelink.play.Repeat
import tunelink.watch.Spoken
import tunelink.watch.Spoken.Only
import tunelink.watch.find

class SpokenTest {
    @Test fun `knows the commands, however they are written down`() {
        assertEquals(Spoken.Pause, Spoken.from("Pause."))
        assertEquals(Spoken.Next, Spoken.from("  next   song on Tune Link "))
        assertEquals(Spoken.Resume, Spoken.from("Play"))
        assertEquals(Spoken.Smart(true), Spoken.from("play some music please"))
        assertEquals(Spoken.Again(Repeat.OFF), Spoken.from("stop repeating"))
        assertEquals(Spoken.Louder(false), Spoken.from("turn it down"))
        assertNull(Spoken.from("what time is it"))
        assertNull(Spoken.from("saltwater radio"))
    }

    @Test fun `takes what comes after play as a name`() {
        assertEquals(Spoken.PlayNamed("saltwater radio"), Spoken.from("Play Saltwater Radio on TuneLink"))
        assertEquals(Spoken.PlayNamed("gym", Only.PLAYLIST), Spoken.from("play my gym playlist"))
        assertEquals(Spoken.PlayNamed("gym", Only.PLAYLIST), Spoken.from("play the playlist gym"))
        assertEquals(Spoken.PlayNamed("oku", Only.ARTIST), Spoken.from("play songs by Oku"))
        assertEquals(Spoken.PlayNamed("dunes", Only.ALBUM), Spoken.from("play the album Dunes"))
        // An app's name in the middle belongs to the song's name.
        assertEquals(Spoken.PlayNamed("on tune link road"), Spoken.from("play on tune link road"))
    }

    private val songs = listOf(
        Track("file:1", "Don't Stop Me Now", listOf("Queen"), "Jazz"),
        Track("file:2", "Halo", listOf("Beyoncé"), "I Am"),
        Track("file:3", "Halo", listOf("Depeche Mode"), "Violator"),
        Track("file:4", "Stand by Me", listOf("Ben E. King"), "Don't Play That Song"),
        Track("file:5", "Skipped", listOf("Queen"), "Jazz"),
    )
    private val library = LibraryView(
        songs, listOf(Playlist("p", "Rock & Roll", 0)), mapOf("p" to listOf(PlaylistItem("i", "p", "a", songs[0]))),
        mapOf("file:3" to 20, "file:5" to -100), isLoaded = true,
    )

    private fun found(name: String, only: Only? = null) = find(library, Spoken.PlayNamed(name, only))

    @Test fun `finds songs without the signs that speech leaves out`() {
        assertEquals("Don't Stop Me Now by Queen", found("dont stop me now")!!.said)
        assertEquals("Stand by Me by Ben E. King", found("stand by me")!!.said)
        assertEquals("Stand by Me by Ben E. King", found("stand by me by ben e king")!!.said)
        // Of two with one name, the better liked one, unless the artist is named.
        assertEquals(2, found("halo")!!.index)
        assertEquals(1, found("halo by beyonce")!!.index)
    }

    @Test fun `finds playlists, artists and albums`() {
        assertEquals("the playlist Rock & Roll", found("rock and roll")!!.said)
        assertEquals("the playlist Rock & Roll", found("rock", Only.PLAYLIST)!!.said)
        assertNull(found("rock")) // only a part, and it may be a song
        val queen = found("queen")!!
        assertEquals("Queen" to listOf("file:1"), queen.said to queen.tracks.map { it.id }) // not the one at -100
        assertEquals("Violator", found("violator", Only.ALBUM)!!.said)
        assertNull(found("queen", Only.ALBUM))
        assertNull(found("!!!"))
    }
}
