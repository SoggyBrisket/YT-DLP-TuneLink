package tunelink.watch

import java.io.Closeable
import java.io.File
import java.io.IOException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.update.Releases

/** Where a device waits on the home network. */
data class Spot(val host: String, val port: Int) {
    companion object {
        /** From what a person typed: "192.168.1.23:41234". */
        fun from(text: String): Spot? {
            val (host, port) = SPOT.matchEntire(text.trim())?.destructured ?: return null
            if (host.split('.').any { it.toInt() > 255 }) return null
            return Spot(host, port.toInt().takeIf { it in 1..65_535 } ?: return null)
        }

        private val SPOT = Regex("([0-9]{1,3}(?:\\.[0-9]{1,3}){3}):([0-9]{1,5})")
    }
}

/** Android's wireless debugging, as other devices offer it. Everything but the flows blocks, and throws an [IOException]. */
interface Debugging {
    /** The devices that show a pairing code now. Looks for as long as it is collected. */
    val pairing: Flow<List<Spot>>

    /** The devices whose wireless debugging is on. */
    val open: Flow<List<Spot>>

    fun pair(at: Spot, code: String)
    fun connect(to: Spot): Debugged

    /** Gives up what the devices know this phone by, so that it can't reach them again. */
    fun forget()
}

interface Debugged : Closeable {
    val isWatch: Boolean

    /** Installs an app or renews it. Null if it worked, or else Android's reason. */
    fun install(app: File): String?

    /** Opens TuneLink there and switches wireless debugging off, which also ends this connection. */
    fun finish()
}

/**
 * Puts the newest TuneLink on a watch from the phone, without the help of the one that is there. The person switches on
 * wireless debugging on the watch and types the code from there.
 */
class WatchInstall(
    private val scope: CoroutineScope,
    private val debugging: Debugging,
    private val releases: Releases,
    private val folder: File,
    private val isOnVpn: () -> Boolean = { false },
    /** Milliseconds to look for the watch on the home network. */
    private val patience: Long = 15_000,
) {
    enum class Step { CODE, DOWNLOADING, PAIRING, FINDING, PORT, INSTALLING, DONE }

    data class View(
        val step: Step = Step.CODE,
        val problem: String? = null,
        /** The watch wasn't found by itself, so its address has to be typed too. */
        val asksAddress: Boolean = false,
    ) {
        val isBusy get() = step != Step.CODE && step != Step.PORT && step != Step.DONE
    }

    private val now = MutableStateFlow(View())
    val view: StateFlow<View> = now.asStateFlow()

    /** Of the watch that this phone is paired with. */
    @Volatile private var host = ""

    /** [address] is what the person typed, or empty. */
    fun start(code: String, address: String) {
        val digits = code.filterNot { it.isWhitespace() }
        if (!CODE.matches(digits)) return now.update { it.copy(problem = "The code has 6 digits.") }
        val typed = if (address.isBlank()) null else Spot.from(address) ?: return now.update { it.copy(problem = ADDRESS) }
        if (!enter(Step.CODE, Step.DOWNLOADING)) return
        run {
            download()
            step(Step.PAIRING)
            val at = typed ?: seen(debugging.pairing) { true }
            if (at == null) {
                now.value = View(Step.CODE, "The phone can't find the watch." + blame(), asksAddress = true)
                return@run
            }
            try {
                runInterruptible { debugging.pair(at, digits) }
            } catch (_: IOException) {
                now.update { it.copy(step = Step.CODE, problem = "The watch didn't accept that. Press Pair new device on it again: it shows a new code and address each time." + blame()) }
                return@run
            }
            host = at.host
            step(Step.FINDING)
            val open = seen(debugging.open) { it.host == host }
            if (open == null) step(Step.PORT) else install(open)
        }
    }

    /** After [Step.PORT]: the watch is paired, but the phone doesn't see where it waits. */
    fun connect(port: String) {
        val open = Spot.from("$host:${port.trim().substringAfterLast(':')}") ?: return now.update { it.copy(problem = "Type the number after the colon.") }
        if (enter(Step.PORT, Step.INSTALLING)) run { install(open) }
    }

    /** For the next time. */
    fun reset() {
        if (!now.value.isBusy) now.value = View()
    }

    private fun run(work: suspend () -> Unit) {
        scope.launch(Dispatchers.IO) {
            try {
                work()
            } catch (_: NoDownload) {
                now.update { it.copy(step = Step.CODE, problem = "Couldn't download the watch app. Is there an internet connection?") }
            } catch (_: IOException) {
                now.update { View(Step.CODE, "The connection to the watch broke off. Please try again." + blame(), it.asksAddress) }
            } finally {
                if (now.value.step != Step.PORT) {
                    file.delete()
                    debugging.forget()
                }
            }
        }
    }

    private val file get() = File(folder, "TuneLink-watch.apk")

    private suspend fun download() {
        try {
            val newest = releases.newest() ?: throw IOException("no watch app")
            folder.mkdirs()
            releases.download(newest, file) {}
        } catch (e: IOException) {
            throw NoDownload(e)
        }
    }

    private class NoDownload(cause: IOException) : IOException(cause)

    private suspend fun seen(devices: Flow<List<Spot>>, isIt: (Spot) -> Boolean): Spot? =
        withTimeoutOrNull(patience) { devices.first { it.any(isIt) }.first(isIt) }

    private suspend fun install(at: Spot) {
        step(Step.INSTALLING)
        val problem = runInterruptible {
            debugging.connect(at).use { watch ->
                if (!watch.isWatch) return@use "That isn't a watch."
                val reason = watch.install(file)
                if (reason == null) watch.finish()
                reason?.let { "The watch refused it: $it" }
            }
        }
        now.value = if (problem == null) View(Step.DONE) else View(Step.CODE, problem)
    }

    private fun step(step: Step) = now.update { it.copy(step = step, problem = null) }

    private fun enter(from: Step, to: Step): Boolean {
        val before = now.value
        return before.step == from && now.compareAndSet(before, before.copy(step = to, problem = null))
    }

    private fun blame() = if (isOnVpn()) " A VPN is on, which can block the home network: switch it off for this." else " Are both on the same Wi-Fi?"

    companion object {
        private val CODE = Regex("[0-9]{6}")
        private const val ADDRESS = "Type the address as the watch shows it, like 192.168.1.23:41234."
    }
}
