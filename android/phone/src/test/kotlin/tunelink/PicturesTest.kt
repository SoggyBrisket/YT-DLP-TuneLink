package tunelink

import com.sun.net.httpserver.HttpServer
import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.UnknownHostException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import tunelink.media.PictureLog
import tunelink.media.PictureReport
import tunelink.media.pictureClient

class PicturesTest {
    private val log = PictureLog()
    private val here = InetAddress.getByName("127.0.0.1")
    private val open = CountDownLatch(16)
    private val pool = Executors.newCachedThreadPool()
    private val server = HttpServer.create(InetSocketAddress(here, 0), 0).apply {
        createContext("/") { exchange ->
            when (exchange.requestURI.path) {
                "/refused" -> exchange.sendResponseHeaders(429, -1)
                else -> {
                    if (exchange.requestURI.path == "/together") {
                        open.countDown()
                        open.await(5, TimeUnit.SECONDS)
                    }
                    exchange.responseHeaders["Content-Type"] = if (exchange.requestURI.path == "/page") "text/html" else "image/jpeg"
                    exchange.sendResponseHeaders(200, 3)
                    exchange.responseBody.write(byteArrayOf(1, 2, 3))
                }
            }
            exchange.close()
        }
        executor = pool
        start()
    }

    @AfterEach fun stop() {
        server.stop(0)
        pool.shutdownNow()
    }

    private fun OkHttpClient.ask(path: String, port: Int = server.address.port): Call =
        newCall(Request.Builder().url("http://pictures.test:$port/$path").build())

    @Test fun `IPv4 is asked first, and no address holds a picture up for long`() {
        val six = InetAddress.getByName("2001:db8::1") // reserved for examples, so nobody answers
        val client = pictureClient(log, { listOf(six, here) }, patienceMs = 500)
        assertEquals(listOf(here, six), client.dns.lookup("pictures.test"))
        client.ask("good").execute().close()
        assertEquals(PictureReport(loaded = 1), log.report.value)

        // The first address takes the connection to nobody's port, the second works.
        val nobody = InetAddress.getByName("127.0.0.2")
        pictureClient(log, { listOf(nobody, here) }, patienceMs = 500).ask("good").execute().close()
        assertEquals(PictureReport(2, 0, mapOf("pictures.test: no connection over IPv4" to 1)), log.report.value)
    }

    @Test fun `a site that takes the question and never answers`() {
        ServerSocket(0, 50, here).use { silent ->
            val start = System.nanoTime()
            assertThrows(IOException::class.java) { pictureClient(log, { listOf(here) }, patienceMs = 100).ask("x", silent.localPort).execute() }
            assertTrue(System.nanoTime() - start < 2_000_000_000)
        }
        assertEquals(PictureReport(0, 1, mapOf("pictures.test: no answer in time" to 1)), log.report.value)
    }

    @Test fun `why pictures don't load is counted`() {
        val client = pictureClient(log, { listOf(here) })
        repeat(2) { client.ask("refused").execute().close() }
        client.ask("page").execute().close()
        assertThrows(IOException::class.java) {
            pictureClient(log, { throw UnknownHostException(it) }).ask("x").execute()
        }
        val expected = mapOf(
            "pictures.test: refused with code 429" to 2,
            "pictures.test: sent something else than a picture" to 1,
            "pictures.test: address not found" to 1,
        )
        assertEquals(PictureReport(0, 4, expected), log.report.value)
    }

    @Test fun `a row that is scrolled away is no failure`() {
        ServerSocket(0, 50, here).use { silent ->
            val done = CountDownLatch(1)
            val call = pictureClient(log, { listOf(here) }).ask("x", silent.localPort)
            call.enqueue(callback { done.countDown() })
            silent.accept().use {
                call.cancel()
                assertTrue(done.await(5, TimeUnit.SECONDS))
            }
        }
        assertEquals(PictureReport(), log.report.value)
    }

    /** The server answers none of them before all are there. */
    @Test fun `many pictures of a site load at once`() {
        val client = pictureClient(log, { listOf(here) })
        val done = CountDownLatch(16)
        repeat(16) { client.ask("together").enqueue(callback { done.countDown() }) }
        assertTrue(done.await(4, TimeUnit.SECONDS))
        assertEquals(PictureReport(loaded = 16), log.report.value)
    }

    private fun callback(done: () -> Unit) = object : Callback {
        override fun onFailure(call: Call, e: IOException) = done()
        override fun onResponse(call: Call, response: Response) = response.use { it.body!!.bytes() }.let { done() }
    }
}
