package tunelink.link

import java.net.URLDecoder
import java.util.Base64
import tunelink.wifi.homeAddress

/** What the PC's QR code says. Scan it inside the app; never accept one from a link or another app. */
class PairingCode private constructor(
    /** The PC's name, to show before connecting. */
    val name: String,
    internal val publicKey: ByteArray,
    internal val secret: ByteArray,
    internal val token: ByteArray,
    /** Like `AA:BB:CC:DD:EE:FF`. Null if the PC didn't say: let the person choose the device. */
    val bluetoothAddress: String?,
    /** Where the PC listens on the home network, like `192.168.1.20:47800`. Empty if it doesn't. */
    val networkAddresses: List<String>,
) {
    override fun toString() = "PairingCode(name=$name)"

    companion object {
        private const val START = "tunelink://pair?"
        private const val MAX_HOSTS = 4
        private val ADDRESS = Regex("([0-9A-F]{2}:){5}[0-9A-F]{2}")

        /** Throws [InvalidPairingCode] if this is some other QR code. */
        fun parse(text: String): PairingCode {
            if (!text.startsWith(START, ignoreCase = true)) {
                throw InvalidPairingCode("this is not a TuneLink pairing code")
            }
            val fields = HashMap<String, String>()
            for (part in text.substring(START.length).split('&')) {
                fields.putIfAbsent(part.substringBefore('='), decode(part.substringAfter('=', "")))
            }
            if (fields["v"] != "1") throw InvalidPairingCode("this pairing code needs a newer version of the app")
            fun bytes(name: String, size: Int): ByteArray {
                val data = try {
                    Base64.getUrlDecoder().decode(fields[name].orEmpty())
                } catch (_: IllegalArgumentException) {
                    null
                }
                return data?.takeIf { it.size == size } ?: throw InvalidPairingCode("this pairing code is incomplete")
            }
            return PairingCode(
                name = displayName(fields["n"].orEmpty()),
                publicKey = bytes("k", KEY_BYTES),
                secret = bytes("s", KEY_BYTES),
                token = bytes("t", 8),
                bluetoothAddress = fields["a"]?.uppercase()?.takeIf(ADDRESS::matches),
                networkAddresses = fields["w"].orEmpty().split(',').filter { homeAddress(it) != null }.take(MAX_HOSTS),
            )
        }

        private fun decode(text: String): String = try {
            // The version that takes a Charset is newer than Android 8.
            URLDecoder.decode(text, "UTF-8")
        } catch (_: IllegalArgumentException) {
            throw InvalidPairingCode("this pairing code is damaged")
        }
    }
}

class InvalidPairingCode(message: String) : IllegalArgumentException(message)
