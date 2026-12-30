package tunelink.media

import java.io.BufferedWriter
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong
import kotlin.concurrent.thread
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.core.Json

/** Its message can be shown to the person. */
open class MediaFailed(message: String, /** Signing in would help. */ val signIn: Boolean = false) : IOException(message)

/** YouTube no longer accepts the sign-in. */
class SignInExpired(message: String) : MediaFailed(message, signIn = true)

/** YouTube refuses this song and would refuse the next one too, so stop asking. */
open class Refused(message: String, signIn: Boolean = false) : MediaFailed(message, signIn)

/** The account was used for as many songs as it may be in an hour. It may be used again in [seconds]. */
class Resting(message: String, val seconds: Long) : Refused(message)

/**
 * The Python program behind search, downloads and the account pages: android/python/phone_helper.py.
 * It starts at the first question and again if it ended.
 *
 * The YouTube sign-in passes through here. Never log a line, not even when something fails.
 */
class Helper(
    private val launch: () -> Process,
    /** The first line for the program. Asked at each start. */
    private val settings: () -> Map<String, Any?>,
    /** Keep this value encrypted under that name, or forget it if it is null. */
    private val keep: (name: String, value: String?) -> Unit,
) : AutoCloseable {
    private class Question(val onProgress: (Long, Long?) -> Unit, val onWait: (Long) -> Unit) {
        val answer = CompletableDeferred<Any?>()
    }

    private class Running(val process: Process, val input: BufferedWriter) {
        val questions = ConcurrentHashMap<Long, Question>()
        @Volatile var isRetired = false
    }

    private val lock = Any()
    private val ids = AtomicLong()
    private var running: Running? = null

    /** Cancelling the caller also stops the work. With [settle] it first waits until that has ended. */
    suspend fun ask(
        op: String,
        vararg args: Pair<String, Any?>,
        settle: Boolean = false,
        onWait: (millis: Long) -> Unit = {},
        onProgress: (done: Long, total: Long?) -> Unit = { _, _ -> },
    ): Any? {
        val id = ids.incrementAndGet()
        val question = Question(onProgress, onWait)
        val to = withContext(Dispatchers.IO) {
            synchronized(lock) {
                val now = running?.takeIf { it.process.isAlive && !it.isRetired } ?: start()
                now.questions[id] = question
                send(now, mapOf("id" to id, "op" to op, "args" to mapOf(*args)))
                now
            }
        }
        try {
            return question.answer.await()
        } catch (e: CancellationException) {
            withContext(NonCancellable + Dispatchers.IO) {
                synchronized(lock) { send(to, mapOf("id" to id, "op" to "cancel")) }
                if (settle) withTimeoutOrNull(SETTLE_MILLIS) { question.answer.join() }
            }
            throw e
        } finally {
            to.questions.remove(id)
            endIfRetired(to)
        }
    }

    /** Uses a fresh program from the next question on. Questions that are open are still answered. */
    fun renew() {
        val old = synchronized(lock) { running.also { it?.isRetired = true } }
        old?.let(::endIfRetired)
    }

    override fun close() {
        synchronized(lock) { running.also { running = null } }?.process?.destroy()
    }

    private fun endIfRetired(r: Running) {
        if (r.isRetired && r.questions.isEmpty()) r.process.destroy()
    }

    private fun start(): Running {
        val process = try {
            launch()
        } catch (e: IOException) {
            throw MediaFailed("The YouTube part of the app could not start. Please try again.")
        }
        val new = Running(process, process.outputStream.bufferedWriter())
        running = new
        // Read away what it complains about, or it would stop once the pipe is full.
        thread(name = "helper-errors", isDaemon = true) {
            try {
                val buffer = ByteArray(8192)
                while (process.errorStream.read(buffer) >= 0) { /* nobody reads it */ }
            } catch (_: IOException) {
                // It ended.
            }
        }
        thread(name = "helper", isDaemon = true) { read(new) }
        send(new, settings())
        return new
    }

    private fun send(to: Running, message: Map<String, Any?>) {
        try {
            to.input.write(Json.write(message))
            to.input.write("\n")
            to.input.flush()
        } catch (_: IOException) {
            // It ended. Its reader tells everyone who waits.
        }
    }

    private fun read(from: Running) {
        try {
            from.process.inputStream.bufferedReader().forEachLine { receive(from, it) }
        } catch (_: Exception) {
            // Handled below: whatever happened, it can't answer any more.
        } finally {
            from.process.destroy()
            synchronized(lock) { from.isRetired = true }
            val lost = MediaFailed("The YouTube part of the app stopped. Please try again.")
            from.questions.values.forEach { it.answer.completeExceptionally(lost) }
        }
    }

    private fun receive(from: Running, line: String) {
        val m = Json.parse(line).asObject() ?: return
        (m["keep"] as String?)?.let { return keep(it, m["value"] as String?) }
        val question = from.questions[m["id"] as? Long ?: return] ?: return
        val progress = m["progress"] as? List<*>
        val error = m["error"] as? String
        when {
            m["wait"] != null -> question.onWait(m["wait"] as Long)
            progress != null -> question.onProgress(progress[0] as Long, progress[1] as Long?)
            error == null -> question.answer.complete(m["result"])
            m["kind"] == "expired" -> question.answer.completeExceptionally(SignInExpired(error))
            m["kind"] == "refused" -> question.answer.completeExceptionally(Refused(error, m["sign_in"] == true))
            m["kind"] == "resting" -> question.answer.completeExceptionally(Resting(error, m["seconds"] as Long))
            else -> question.answer.completeExceptionally(MediaFailed(error, m["sign_in"] == true))
        }
    }

    private companion object {
        const val SETTLE_MILLIS = 5000L
    }
}

@Suppress("UNCHECKED_CAST")
internal fun Any?.asObject(): Map<String, Any?>? = this as? Map<String, Any?>
