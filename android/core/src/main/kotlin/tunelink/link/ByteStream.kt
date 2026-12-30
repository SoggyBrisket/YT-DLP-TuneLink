package tunelink.link

import java.io.DataInputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.ScheduledThreadPoolExecutor
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** The link ended, on purpose or not. */
class LinkClosed(message: String, cause: Throwable? = null) : IOException(message, cause)

/**
 * What carries the bytes: a connected Bluetooth socket, or a network socket (`networkStream`).
 *
 * [closeLink] has to wake a blocked read, as BluetoothSocket.close() does. Bluetooth sockets have no
 * read timeout of their own, so this class closes the link when time runs out.
 */
class ByteStream(
    input: InputStream,
    private val output: OutputStream,
    /** Over the home network, not Bluetooth. */
    internal val isNetwork: Boolean,
    private val closeLink: () -> Unit,
) {
    constructor(input: InputStream, output: OutputStream, closeLink: () -> Unit) : this(input, output, false, closeLink)

    private val input = DataInputStream(input)
    private val closed = AtomicBoolean()

    private class Limit(val nanos: Long, val restartsOnData: Boolean)

    @Volatile private var limit: Limit? = null
    @Volatile private var since = System.nanoTime()

    private val timer = ScheduledThreadPoolExecutor(1) { Thread(it, "link-timer").apply { isDaemon = true } }

    init {
        timer.scheduleWithFixedDelay({
            val limit = limit
            if (limit != null && System.nanoTime() - since > limit.nanos) close()
        }, 250, 250, TimeUnit.MILLISECONDS)
    }

    internal fun closeAfter(seconds: Long) = setLimit(Limit(TimeUnit.SECONDS.toNanos(seconds), false))

    internal fun closeWhenSilentFor(seconds: Long) = setLimit(Limit(TimeUnit.SECONDS.toNanos(seconds), true))

    private fun setLimit(new: Limit) {
        since = System.nanoTime()
        limit = new
    }

    internal fun read(n: Int): ByteArray = attempt {
        ByteArray(n).also {
            input.readFully(it)
            if (limit?.restartsOnData == true) since = System.nanoTime()
        }
    }

    internal fun write(data: ByteArray) = attempt {
        output.write(data)
        output.flush()
    }

    private fun <T> attempt(block: () -> T): T {
        if (closed.get()) throw LinkClosed("the link is closed")
        try {
            return block()
        } catch (e: IOException) {
            throw LinkClosed("the link was lost", e)
        }
    }

    /** Ends the link and wakes a blocked reader. Safe to call twice, from any thread. */
    fun close() {
        if (!closed.compareAndSet(false, true)) return
        timer.shutdown()
        try {
            closeLink()
        } catch (_: IOException) {
            // It was already gone.
        }
    }
}
