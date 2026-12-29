package tunelink.link

import java.io.IOException
import java.security.GeneralSecurityException

/**
 * The other device refused, or isn't the one it should be. It never says why. After reconnecting to a
 * paired device fails this way, the person may have unpaired there: offer to scan a new code.
 */
class HandshakeFailed(cause: Throwable) : IOException("the other device did not accept the connection", cause)

/** This device's long-lived key. Load it with [IdentityFile]. */
class Identity internal constructor(internal val privateKey: ByteArray) {
    init {
        require(privateKey.size == KEY_BYTES) { "wrong key size" }
    }

    val publicKey: ByteArray = publicKeyOf(privateKey)

    companion object {
        fun generate() = Identity(randomBytes(KEY_BYTES))
    }
}

/** Encrypted messages over a [ByteStream], after a handshake proved who is on the other side. */
internal class SecureChannel private constructor(
    private val stream: ByteStream,
    private val sending: CipherState,
    private val receiving: CipherState,
    val peerKey: ByteArray,
) {
    private val writeLock = Any() // the order of encryption must match the order on the wire

    fun send(plaintext: ByteArray) = synchronized(writeLock) {
        require(plaintext.size <= MAX_PLAINTEXT) { "message is too large" }
        stream.write(framed(sending.encrypt(plaintext)))
    }

    /** Only one thread may receive. */
    fun receive(): ByteArray {
        val sealed = readFramed(stream)
        return try {
            receiving.decrypt(sealed)
        } catch (e: GeneralSecurityException) {
            stream.close()
            throw LinkClosed("a message was altered on the way", e)
        }
    }

    fun closeWhenSilentFor(seconds: Long) = stream.closeWhenSilentFor(seconds)

    fun close() = stream.close()

    companion object {
        private const val MAX_PLAINTEXT = 65535 - 16
        private const val HANDSHAKE_SECONDS = 15L
        private val MAGIC = byteArrayOf(0x54, 0x4C, 1) // last byte: protocol version

        /** The first time, with a scanned code. */
        fun pair(stream: ByteStream, me: Identity, code: PairingCode) =
            connect(stream, me, MAGIC + 'P'.code.toByte() + code.token, code.publicKey, code.secret)

        fun reconnect(stream: ByteStream, me: Identity, peerKey: ByteArray) =
            connect(stream, me, MAGIC + 'R'.code.toByte(), peerKey, null)

        /**
         * The other way round, for Wi-Fi: waits for a paired device to reconnect. Sends nothing until
         * [peerKey] is proven. The first message can still be a replay, so the caller must change
         * nothing before the first [receive] has succeeded.
         */
        fun answer(stream: ByteStream, me: Identity, peerKey: ByteArray): SecureChannel = handshake(stream) {
            val prologue = MAGIC + 'R'.code.toByte()
            if (!stream.read(prologue.size).contentEquals(prologue)) {
                throw GeneralSecurityException("not a reconnecting TuneLink device")
            }
            val noise = NoiseHandshake(false, prologue, me.privateKey)
            noise.readFirst(readFramed(stream))
            if (!noise.remoteStatic.contentEquals(peerKey)) {
                throw GeneralSecurityException("not the device that was invited")
            }
            stream.write(framed(noise.writeSecond()))
            val (sending, receiving) = noise.split()
            SecureChannel(stream, sending, receiving, peerKey)
        }

        private fun connect(
            stream: ByteStream, me: Identity, prologue: ByteArray, peerKey: ByteArray, secret: ByteArray?,
        ): SecureChannel = handshake(stream) {
            val noise = NoiseHandshake(true, prologue, me.privateKey, peerKey, secret)
            stream.write(prologue + framed(noise.writeFirst()))
            noise.readSecond(readFramed(stream))
            val (sending, receiving) = noise.split()
            SecureChannel(stream, sending, receiving, peerKey)
        }

        /** The time limit stays until the caller has the other side's hello and sets another. */
        private fun handshake(stream: ByteStream, steps: () -> SecureChannel): SecureChannel {
            stream.closeAfter(HANDSHAKE_SECONDS)
            try {
                return steps()
            } catch (e: Exception) {
                stream.close()
                throw if (e is LinkClosed || e is GeneralSecurityException) HandshakeFailed(e) else e
            }
        }

        private fun framed(data: ByteArray) = byteArrayOf((data.size shr 8).toByte(), data.size.toByte()) + data

        private fun readFramed(stream: ByteStream): ByteArray {
            val (high, low) = stream.read(2)
            return stream.read((high.toInt() and 255 shl 8) or (low.toInt() and 255))
        }
    }
}
