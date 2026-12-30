package tunelink

import java.io.File
import java.io.IOException
import java.nio.file.Path
import java.util.concurrent.CountDownLatch
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.core.AudioFolder
import tunelink.core.Store
import tunelink.core.Track
import tunelink.media.Chosen
import tunelink.media.ChosenFile
import tunelink.media.Helper
import tunelink.media.HelperSongFiles
import tunelink.media.Import
import tunelink.media.Imports

/** With the real Python helper and real sound files. */
class ImportsTest {
    @TempDir lateinit var folder: Path
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val store = Store(TestDatabase())
    private val audio by lazy { AudioFolder(folder.resolve("audio").toFile(), store) }
    private val shown = AtomicInteger()
    private val helper = Helper(
        launch = {
            ProcessBuilder(System.getProperty("tunelink.python"), "$repo/android/phone/src/test/python/fake_helper.py")
                .apply { environment()["PYTHONPATH"] = "$repo/pc/src:$repo/android/python" }.start()
        },
        settings = { mapOf("ytdlp" to listOf("none")) },
        keep = { _, _ -> },
    )
    private val imports by lazy {
        Imports(scope, store, audio, HelperSongFiles(helper), { JPEG }) { shown.incrementAndGet() }
    }

    @AfterEach fun close() {
        scope.cancel()
        helper.close()
    }

    private class Sound(override val name: String, private val from: File) : ChosenFile {
        override val size = from.length()
        override fun open() = from.inputStream()
    }

    private fun sound(name: String, like: String = "tone.${name.substringAfterLast('.')}") =
        Sound(name, File("$repo/pc/tests/data/import/$like"))

    private fun chosen(vararg files: ChosenFile, folder: String? = null) = object : Chosen {
        override val folder = folder
        override fun files() = files.toList()
    }

    private fun bring(vararg files: ChosenFile): Import {
        imports.start(chosen(*files))
        waitFor("the end") { imports.state.value?.end != null }
        assertTrue(audio.root.list()!!.none { it.startsWith(".import-") })
        return imports.state.value!!.also { imports.forget() }
    }

    @Test fun `every type joins the library with the id that the PC would give it`() {
        val names = listOf("Ann - One.mp3", "Ann - Two.m4a", "Ann - Three.flac", "Ann - Four.opus", "Ann - Five.webm")
        val done = bring(*names.map { sound(it) }.toTypedArray())
        assertEquals(5, done.added, done.failed.toString())
        assertEquals("Imported 5 songs.", done.end)
        assertEquals(setOf("One", "Two", "Three", "Four", "Five"), store.tracks().map { it.title }.toSet())
        for (t in store.tracks()) {
            assertEquals(listOf("Ann"), t.artists)
            assertEquals("file:${store.file(t.id)!!.sha256}", t.id)
        }
        val one = store.tracks().first { it.title == "One" }
        assertArrayEquals(File("$repo/pc/tests/data/import/tone.mp3").readBytes(), audio.find(one.id)!!.readBytes())
        assertTrue(shown.get() > 0)
        val again = bring(*names.map { sound(it) }.toTypedArray())
        assertEquals(listOf(5, 0), listOf(again.known, again.added))
    }

    @Test fun `tags, a cover and lyrics come along`() {
        val tagged = folder.resolve("tagged.mp3").toFile()
        val code = """
import shutil, sys
from mutagen.id3 import ID3, TIT2, TPE1, APIC, USLT
shutil.copy(sys.argv[1], sys.argv[2])
t = ID3()
t.add(TIT2(encoding=3, text="T\u00f6ne")); t.add(TPE1(encoding=3, text="Ann"))
t.add(APIC(encoding=3, mime="image/gif", type=3, desc="", data=b"GIF89a"))
t.add(USLT(encoding=3, lang="eng", desc="", text="La\nLi"))
t.save(sys.argv[2])
"""
        ProcessBuilder(System.getProperty("tunelink.python"), "-c", code, "$repo/pc/tests/data/import/tone.mp3", tagged.path)
            .inheritIO().start().waitFor()
        bring(Sound("x.mp3", tagged))
        val song = store.tracks().single()
        assertEquals("Töne", song.title)
        assertEquals("La\nLi", store.lyrics(song.id)!!.text)
        assertArrayEquals(JPEG, audio.covers.find(song.id)!!.readBytes()) // it had to be made anew
    }

    @Test fun `songs that are here already, or lack their sound`() {
        store.addTrack(Track("yt:aaaaaaaaaaa", "One", listOf("Ann"), "LP", 2_050))
        val first = bring(sound("Ann - One.mp3"))
        assertEquals(listOf(1, 0), listOf(first.filled, first.added))
        assertEquals("audio/mpeg", store.file("yt:aaaaaaaaaaa")!!.mime)
        assertEquals("1 song you already had.", bring(sound("Ann - One.m4a")).end)
        assertEquals(1, store.tracks().size)
    }

    @Test fun `one bad file doesn't stop the rest`() {
        val gone = object : ChosenFile {
            override val name = "gone.mp3"
            override val size = null
            override fun open() = throw IOException()
        }
        val done = bring(gone, sound("film.webm", "film.webm"), sound("l.m4a", "lossless.m4a"), sound("old.wma", "tone.mp3"), sound("Ann - One.mp3"))
        assertEquals(1, done.added)
        assertEquals(listOf("gone.mp3", "film.webm", "l.m4a", "old.wma"), done.failed.map { it.first })
        assertEquals("it is a video", done.failed[1].second)
    }

    @Test fun `a folder asks first, and it can be stopped`() {
        imports.start(chosen(sound("Ann - One.mp3"), folder = "Music"))
        waitFor("the question") { imports.state.value?.question != null }
        assertEquals("Music", imports.state.value!!.question!!.folder)
        imports.answer(false)
        assertNull(imports.state.value)
        assertTrue(store.tracks().isEmpty())

        val isOpen = CountDownLatch(1)
        val slow = object : ChosenFile by sound("slow.mp3") {
            override fun open() = object : java.io.InputStream() {
                override fun read(): Int {
                    isOpen.countDown()
                    Thread.sleep(20)
                    return 0
                }

                override fun read(b: ByteArray, off: Int, len: Int) = read().let { 1 }
            }
        }
        imports.start(chosen(sound("Ann - One.mp3"), slow, folder = "Music"))
        waitFor("the question") { imports.state.value?.question != null }
        imports.answer(true)
        isOpen.await()
        imports.stop()
        waitFor("the end") { imports.state.value?.end != null }
        assertEquals("Stopped. Imported 1 song.", imports.state.value!!.end)
        assertTrue(audio.root.list()!!.none { it.startsWith(".import-") })
        imports.start(chosen(folder = "Empty"))
        waitFor("the end") { imports.state.value?.end?.startsWith("There are no") == true }
    }

    @Test fun `music in a folder is known by its name`() {
        assertEquals(listOf(true, true, false, false, false), listOf("a.MP3", "b.wma", "._a.mp3", "cover.jpg", "mp3").map(Imports::isMusic))
    }

    private companion object {
        val JPEG = byteArrayOf(-1, -40, -1, -64, 0, 17, 8, 0, 64, 0, 64, 1, 2, 3)
    }
}
