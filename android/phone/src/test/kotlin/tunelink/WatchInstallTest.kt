package tunelink

import com.sun.net.httpserver.HttpServer
import java.io.File
import java.io.IOException
import java.net.InetSocketAddress
import java.nio.file.Path
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.update.Releases
import tunelink.update.WATCH_APP
import tunelink.watch.Debugged
import tunelink.watch.Debugging
import tunelink.watch.Spot
import tunelink.watch.WatchInstall
import tunelink.watch.WatchInstall.Step

class WatchInstallTest {
    @TempDir lateinit var folder: Path
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val app = ByteArray(100_000) { it.toByte() }
    private val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0).apply {
        createContext("/") { exchange ->
            val list = """[{"tag_name":"v0.3.0","draft":false,"prerelease":false,"assets":[
                {"name":"TuneLink-watch-0.3.0.apk","state":"uploaded","size":${app.size}}]}]"""
            val body = if (exchange.requestURI.path == "/list") list.toByteArray() else app
            exchange.sendResponseHeaders(200, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
        }
        start()
    }

    /** What was done with the pretended watch. */
    private val done = CopyOnWriteArrayList<String>()
    private var refusal: String? = null
    private var watch = true
    private val pairing = MutableStateFlow(listOf(Spot("10.0.0.5", 37_000)))
    private val open = MutableStateFlow(listOf(Spot("10.0.0.9", 1), Spot("10.0.0.5", 41_000)))
    private val debugging = object : Debugging {
        override val pairing = this@WatchInstallTest.pairing
        override val open = this@WatchInstallTest.open
        override fun pair(at: Spot, code: String) {
            if (code != "123456") throw IOException("wrong code")
            done += "paired ${at.host}:${at.port}"
        }

        override fun connect(to: Spot) = object : Debugged {
            override val isWatch get() = watch
            override fun install(app: File): String? {
                done += "installed ${app.length()} at ${to.host}:${to.port}"
                return refusal
            }

            override fun finish() { done += "finished" }
            override fun close() { done += "closed" }
        }

        override fun forget() { done += "forgot" }
    }

    private fun install(vpn: Boolean = false): WatchInstall {
        val base = "http://127.0.0.1:${server.address.port}"
        return WatchInstall(scope, debugging, Releases("$base/list", "$base/files", WATCH_APP), folder.toFile(), { vpn }, patience = 300)
    }

    private fun WatchInstall.wait(until: (WatchInstall.View) -> Boolean) = runBlocking { withTimeout(10_000) { view.first(until) } }
    private fun forgotten() { while (done.lastOrNull() != "forgot") Thread.sleep(5) }

    @AfterEach fun close() {
        scope.cancel()
        server.stop(0)
    }

    @Test fun `finds the watch, installs and leaves nothing behind`() {
        val install = install()
        install.start("123 456", "")
        assertNull(install.wait { it.step == Step.DONE }.problem)
        forgotten()
        assertEquals(listOf("paired 10.0.0.5:37000", "installed 100000 at 10.0.0.5:41000", "finished", "closed", "forgot"), done)
        assertFalse(folder.resolve("TuneLink-watch.apk").toFile().exists())
        install.reset()
        assertEquals(Step.CODE, install.view.value.step)
    }

    @Test fun `asks for what it can't find`() {
        pairing.value = emptyList()
        open.value = listOf(Spot("10.0.0.9", 1)) // another device
        val install = install(vpn = true)
        install.start("123456", "")
        val view = install.wait { it.problem != null }
        assertTrue(view.asksAddress)
        assertTrue("VPN" in view.problem!!)
        install.start("123456", "10.0.0.5:37001")
        install.wait { it.step == Step.PORT }
        install.connect("x")
        assertEquals(Step.PORT, install.view.value.step)
        install.connect("41001")
        install.wait { it.step == Step.DONE }
        assertTrue("installed 100000 at 10.0.0.5:41001" in done)
    }

    @Test fun `says why it didn't work`() {
        val install = install()
        install.start("12345", "")
        assertEquals("The code has 6 digits.", install.view.value.problem)
        install.start("123456", "10.0.0.5")
        assertTrue("192.168" in install.view.value.problem!!)
        install.start("654321", "")
        assertTrue("didn't accept" in install.wait { it.step == Step.CODE && it.problem?.startsWith("The watch") == true }.problem!!)
        forgotten()
        refusal = "INSTALL_FAILED_VERIFICATION_FAILURE"
        install.start("123456", "")
        assertEquals("The watch refused it: $refusal", install.wait { it.step == Step.CODE && it.problem?.contains("refused") == true }.problem)
        assertFalse("finished" in done) // wireless debugging stays on for another try
        watch = false
        install.start("123456", "")
        assertEquals("That isn't a watch.", install.wait { it.problem == "That isn't a watch." }.problem)
        assertEquals(1, done.count { it.startsWith("installed") })
    }

    @Test fun `takes only addresses`() {
        assertEquals(Spot("192.168.1.23", 41_234), Spot.from(" 192.168.1.23:41234 "))
        for (odd in listOf("", "192.168.1.23", "a.b.c.d:1", "1.2.3.4:0", "1.2.3.4:70000", "1.2.3.256:5")) assertNull(Spot.from(odd), odd)
    }
}
