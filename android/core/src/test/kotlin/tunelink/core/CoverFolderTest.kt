package tunelink.core

import java.awt.image.BufferedImage
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import javax.imageio.ImageIO
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.TestDatabase

class CoverFolderTest {
    private fun picture(type: String, width: Int, height: Int) = ByteArrayOutputStream().also {
        ImageIO.write(BufferedImage(width, height, BufferedImage.TYPE_INT_RGB), type, it)
    }.toByteArray()

    private fun webp(kind: String, vararg rest: Int) =
        "RIFF....WEBP$kind....".toByteArray() + ByteArray(rest.size) { rest[it].toByte() }

    @Test
    fun `only pictures that are safe to open`() {
        assertEquals("image/jpeg", CoverFolder.pictureType(picture("jpg", 544, 300)))
        assertEquals("image/png", CoverFolder.pictureType(picture("png", 300, 544)))
        assertNull(CoverFolder.pictureType(picture("png", 5000, 10)))
        assertNull(CoverFolder.pictureType(picture("jpg", 10, 5000)))
        val webps = mapOf(
            webp("VP8X", 0, 0, 0, 0, 31, 2, 0, 31, 2, 0) to true,
            webp("VP8X", 0, 0, 0, 0, 31, 2, 1, 31, 2, 0) to false,
            webp("VP8 ", 0, 0, 0, 157, 1, 42, 32, 2, 32, 2) to true,
            webp("VP8L", 47, 31, 194, 135, 0) to true,
            webp("VP8L", 47, 255, 255, 255, 15) to false,
        )
        for ((data, isGood) in webps) assertEquals("image/webp".takeIf { isGood }, CoverFolder.pictureType(data))
        for (bad in listOf("<svg/>", "", "RIFF", "\u0089PNG")) assertNull(CoverFolder.pictureType(bad.toByteArray(Charsets.ISO_8859_1)))
        assertNull(CoverFolder.pictureType(picture("jpg", 100, 100).copyOf(30)))
    }

    @Test
    fun `only played songs lose their picture, and can be looked up again`(@TempDir folder: File) {
        val store = Store(TestDatabase())
        val audio = AudioFolder(folder, store)
        val ids = listOf("saved", "removed", "here", "played", "gone", "gone too").associateWith { "yt:$it" } + ("file" to "file:x")
        val shared = picture("jpg", 50, 50)
        for (id in ids.values) audio.covers.adopt(id, if (id == "yt:gone too") picture("jpg", 60, 60) else shared)
        for (id in ids.values) store.setLooked(id, setOf("cover", "lyrics"))
        for (name in listOf("saved", "removed")) store.addTrack(Track(ids.getValue(name), name))
        store.removeTrack("yt:removed") // Undo brings it back
        audio.adopt("yt:here", File(folder, "new").apply { writeText("sound") }, "audio/mp4")

        assertTrue(audio.covers.dropLoose(setOf("yt:played")))
        val left = ids.values.toSet() - "yt:gone" - "yt:gone too"
        assertEquals(left, audio.covers.all().keys)
        assertEquals(1, File(folder, "covers").list()!!.size)
        assertEquals(left, store.looked(60_000).filter { it.second == "cover" }.map { it.first }.toSet())
        assertTrue(("yt:gone" to "lyrics") in store.looked(60_000))
        assertFalse(audio.covers.dropLoose(setOf("yt:played")))
    }

    @Test
    fun `an album shares one file, and a lost one is lacking again`(@TempDir folder: File) {
        val covers = AudioFolder(folder, Store(TestDatabase())).covers
        val data = picture("jpg", 50, 50)
        for (id in listOf("yt:../../x", "yt:b")) covers.adopt(id, data)
        assertEquals(1, File(folder, "covers").list()!!.size)
        assertEquals(covers.find("yt:../../x"), covers.find("yt:b"))
        assertThrows(IOException::class.java) { covers.adopt("yt:c", ByteArray(10)) }
        covers.find("yt:b")!!.delete()
        assertEquals(emptyMap<String, File>(), covers.all())
        assertNull(covers.find("yt:b"))
    }
}
