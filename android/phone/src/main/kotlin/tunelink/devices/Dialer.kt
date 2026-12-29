package tunelink.devices

import kotlinx.coroutines.flow.StateFlow
import tunelink.link.ByteStream

enum class Radio { READY, OFF, NOT_ALLOWED, MISSING }

/** A computer this phone has met over Bluetooth, for pairing codes that don't say which one to call. */
data class Nearby(val name: String, val address: String)

/** Connects to the TuneLink service of a PC. Bluetooth in the app, a local socket in tests. */
interface Dialer {
    val radio: StateFlow<Radio>

    /** Blocks. Throws IOException if the PC isn't there. */
    fun dial(address: String): ByteStream

    fun known(): List<Nearby>
}
