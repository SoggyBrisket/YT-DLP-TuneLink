package tunelink

import com.sun.net.httpserver.HttpServer
import java.io.File
import java.net.InetSocketAddress
import java.nio.file.Path
import java.security.MessageDigest
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.update.Installer
import tunelink.update.Release
import tunelink.update.Releases
import tunelink.update.Road
import tunelink.update.Step
import tunelink.update.UpdateView
import tunelink.update.Updates
import tunelink.update.isNewer
import tunelink.update.newest

class UpdatesTest {
    @TempDir lateinit var folder: Path
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val asked = CopyOnWriteArrayList<String>()
    private val app = ByteArray(200_000) { (it * 7).toByte() }
    private var list = "[]"
    @Volatile private var time = 1_000_000_000_000L
    private val values = HashMap<String, String?>()
    private val settings = Settings(object : KeyValues {
        override fun get(key: String) = values[key]
        override fun set(key: String, value: String?) { values[key] = value }
    })

    private val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0).apply {
        createContext("/") { exchange ->
            asked += exchange.requestURI.path
            val body = if (exchange.requestURI.path == "/list") list.toByteArray() else app
            exchange.sendResponseHeaders(200, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
        }
        start()
    }

    private val installer = object : Installer {
        override var isAllowed = true
        var questions = 0
        var installed: ByteArray? = null
        var answer: String? = null

        /** Android says nothing: its answers wait here. */
        var silent: MutableList<(String?) -> Unit>? = null
        override fun askToAllow() { questions++ }
        override fun install(file: File, onEnd: (String?) -> Unit) {
            installed = file.readBytes()
            silent?.add(onEnd) ?: onEnd(answer)
        }
    }

    private fun updates(version: String = "0.2.0"): Updates {
        val base = "http://127.0.0.1:${server.address.port}"
        return Updates(scope, settings, version, Releases("$base/list", "$base/files"), installer, folder.resolve("u").toFile()) { time }
    }

    @AfterEach fun close() {
        scope.cancel()
        server.stop(0)
    }

    private fun release(
        version: String, size: Int = app.size, digest: String? = "sha256:${sha(app)}", file: String = "TuneLink-$version.apk",
        draft: Boolean = false, prerelease: Boolean = false,
    ) = """{"tag_name":"v$version","draft":$draft,"prerelease":$prerelease,"assets":[{"name":"other.exe","state":"uploaded","size":5},
        {"name":"$file","state":"uploaded","size":$size,"digest":${digest?.let { "\"$it\"" }}}]}"""

    private fun sha(b: ByteArray) = MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it) }

    private fun Updates.wait(until: (UpdateView) -> Boolean) = runBlocking { withTimeout(10_000) { view.first(until) } }

    @Test fun `compares versions by number`() {
        assertTrue(isNewer("0.10.0", "0.9.1"))
        assertTrue(isNewer("1.0", "0.9.9"))
        assertFalse(isNewer("0.2", "0.2.0"))
        assertFalse(isNewer("0.1.9", "0.2.0"))
        for (odd in listOf("1", "", "1.0-beta", "1.0/../..", "9999999.0", "١.٠")) assertFalse(isNewer(odd, "0.1.0"), odd)
    }

    @Test fun `takes the highest finished version that has an app`() {
        val all = listOf(
            """{"tag_name":"v1.0.0","draft":false,"prerelease":false,"assets":[]}""", // like the empty one on GitHub
            release("0.3.0"), release("0.10.0", digest = null), release("0.9.0"), release("5.0.0", draft = true),
            release("4.0.0", prerelease = true), release("3.0.0", file = "TuneLink-2.0.0.apk"), release("2.0.0", size = 0),
            """{"tag_name":7}""", "null",
        )
        assertEquals(Release("0.10.0", app.size.toLong(), null), newest(all.toString()))
        assertNull(newest("[]"))
    }

    @Test fun `finds, downloads and installs a newer version`() {
        list = "[${release("0.3.0")}]"
        val updates = updates()
        updates.start()
        assertEquals("0.3.0", updates.wait { it.found != null }.found!!.version)
        assertNull(installer.installed) // not before the person says so
        updates.install()
        updates.wait { it.step == Step.NONE && installer.installed != null }
        assertArrayEquals(app, installer.installed)
        assertEquals(listOf("/list", "/list", "/files/v0.3.0/TuneLink-0.3.0.apk"), asked)
        assertFalse(folder.resolve("u/TuneLink.apk").toFile().exists())
    }

    @Test fun `offers the update again when Android never answers`() {
        list = "[${release("0.3.0")}]"
        val answers = CopyOnWriteArrayList<(String?) -> Unit>().also { installer.silent = it }
        val updates = updates().apply { checkNow() }
        updates.wait { it.found != null }
        updates.install()
        updates.wait { it.step == Step.INSTALLING }
        fun asked(times: Int) { while (answers.size < times) Thread.sleep(10) }
        asked(1)
        time += 59_000
        Thread.sleep(1_500)
        assertEquals(Step.INSTALLING, updates.view.value.step)
        time += 1_000
        val view = updates.wait { it.step == Step.NONE }
        assertEquals(Updates.NO_WORD, view.problem)
        assertEquals("0.3.0", view.found!!.version)
        updates.install()
        asked(2)
        answers[0]("too late")
        assertEquals(Step.INSTALLING to null, updates.view.value.let { it.step to it.problem })
        answers[1]("refused")
        assertEquals("refused", updates.wait { it.step == Step.NONE }.problem)
        answers[0]("later still")
        assertEquals("later still", updates.view.value.problem)
    }

    @Test fun `installs the newest even if an older one was offered`() {
        list = "[${release("0.3.0")}]"
        updates().apply { checkNow() }.wait { it.found != null }
        val updates = updates()
        assertEquals("0.3.0", updates.view.value.found!!.version) // remembered
        list = "[${release("0.4.0")},${release("0.3.0")}]"
        updates.install()
        assertEquals("0.4.0", updates.wait { it.step == Step.NONE && installer.installed != null }.found!!.version)
        assertEquals("/files/v0.4.0/TuneLink-0.4.0.apk", asked.last())
        assertEquals("0.4.0", updates().view.value.found!!.version)
    }

    @Test fun `installs the known one if GitHub gives no answer, and nothing if it was withdrawn`() {
        list = "[${release("0.3.0")}]"
        val updates = updates()
        updates.checkNow()
        updates.wait { it.found != null }
        list = "nonsense"
        updates.install()
        updates.wait { it.step == Step.NONE && installer.installed != null }
        assertEquals("/files/v0.3.0/TuneLink-0.3.0.apk", asked.last())
        installer.installed = null
        list = "[]"
        updates.install()
        assertNull(updates.wait { it.isNewest }.found)
        assertNull(installer.installed)
    }

    @Test fun `never installs a damaged download`() {
        for (bad in listOf(release("0.3.0", digest = "sha256:${sha(ByteArray(1))}"), release("0.3.0", size = 10), release("0.3.0", size = 999_999))) {
            list = "[$bad]"
            val updates = updates()
            updates.checkNow()
            updates.wait { it.found != null }
            updates.install()
            assertNotNull(updates.wait { it.problem != null }.found)
            assertNull(installer.installed)
            settings.updateFound.set("")
        }
    }

    @Test fun `asks for Android's permission first`() {
        list = "[${release("0.3.0")}]"
        installer.isAllowed = false
        val updates = updates()
        updates.checkNow()
        updates.wait { it.found != null }
        updates.install()
        assertEquals(Updates.NOT_ALLOWED, updates.view.value.problem)
        assertEquals(1, installer.questions)
        installer.isAllowed = true
        installer.answer = "no"
        updates.install()
        assertEquals("no", updates.wait { it.step == Step.NONE && installer.installed != null }.problem)
    }

    @Test fun `asks GitHub by itself at most every six hours, and not at all when switched off`() {
        list = "[${release("0.3.0")}]"
        updates().apply { start() }.wait { it.found != null }
        time += 6 * 3_600_000 - 1
        val again = updates()
        assertEquals("0.3.0", again.view.value.found!!.version) // remembered
        again.start()
        assertNull(updates("0.3.0").view.value.found) // installed meanwhile
        Thread.sleep(300)
        assertEquals(1, asked.size)
        time += 1
        settings.lookForUpdates.set(false)
        updates().start()
        Thread.sleep(300)
        assertEquals(1, asked.size)
        settings.lookForUpdates.set(true)
        updates().start()
        runBlocking { withTimeout(5_000) { while (asked.size < 2) kotlinx.coroutines.delay(10) } }
    }

    @Test fun `says so when there is nothing newer or no answer`() {
        list = "[${release("0.2.0")}]"
        val updates = updates()
        updates.checkNow()
        assertNull(updates.wait { it.isNewest }.found)
        list = "nonsense"
        updates.checkNow()
        updates.wait { it.problem != null }
    }

    @Test fun `a road that breaks is followed by another, and the file is whole`() = runBlocking {
        var tries = 0
        val road = Road { fetch ->
            try {
                fetch { tries++; throw java.io.IOException("this Wi-Fi leads nowhere") }
            } catch (_: java.io.IOException) {
                fetch { tries++; it.openConnection() }
            }
        }
        val address = "http://127.0.0.1:${server.address.port}"
        val file = File(folder.toFile(), "app.apk")
        Releases("$address/list", address, road = road).download(Release("9.9.9", app.size.toLong(), null), file) {}
        assertEquals(2, tries)
        assertArrayEquals(app, file.readBytes())
    }
}
