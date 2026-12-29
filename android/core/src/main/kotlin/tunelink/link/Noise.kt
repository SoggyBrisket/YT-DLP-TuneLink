package tunelink.link

import java.security.GeneralSecurityException
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import org.bouncycastle.crypto.InvalidCipherTextException
import org.bouncycastle.crypto.modes.ChaCha20Poly1305
import org.bouncycastle.crypto.params.AEADParameters
import org.bouncycastle.crypto.params.KeyParameter
import org.bouncycastle.math.ec.rfc7748.X25519

/*
 * The two handshakes of docs/protocol.md, step by step as in the Noise specification, revision 34
 * (noiseprotocol.org): Noise_IK and Noise_IKpsk2 with 25519, ChaChaPoly and SHA256. The primitives
 * come from Bouncy Castle and the platform. java-noise needs algorithms that Android 8 lacks.
 * Both must keep passing protocol/noise-vectors.json.
 */

internal const val KEY_BYTES = 32
private const val TAG_BYTES = 16

internal fun randomBytes(n: Int) = ByteArray(n).also { SecureRandom().nextBytes(it) }

internal fun publicKeyOf(privateKey: ByteArray) =
    ByteArray(KEY_BYTES).also { X25519.scalarMultBase(privateKey, 0, it, 0) }

private fun agree(privateKey: ByteArray, publicKey: ByteArray): ByteArray {
    val shared = ByteArray(KEY_BYTES)
    if (!X25519.calculateAgreement(privateKey, 0, publicKey, 0, shared, 0)) {
        throw GeneralSecurityException("the other side sent a key that can't be used")
    }
    return shared
}

/** One direction of encryption. Each message uses the next number, so order matters. */
internal class CipherState(private val key: ByteArray) {
    private var n = 0L

    fun encrypt(plaintext: ByteArray, ad: ByteArray = ByteArray(0)) = run(true, plaintext, ad)

    fun decrypt(ciphertext: ByteArray, ad: ByteArray = ByteArray(0)): ByteArray {
        if (ciphertext.size < TAG_BYTES) throw GeneralSecurityException("message is too short")
        return run(false, ciphertext, ad)
    }

    private fun run(encrypt: Boolean, input: ByteArray, ad: ByteArray): ByteArray {
        val nonce = ByteArray(12)
        for (i in 0 until 8) nonce[4 + i] = (n ushr (8 * i)).toByte()
        val cipher = ChaCha20Poly1305()
        cipher.init(encrypt, AEADParameters(KeyParameter(key), 8 * TAG_BYTES, nonce, ad))
        val out = ByteArray(cipher.getOutputSize(input.size))
        try {
            val done = cipher.processBytes(input, 0, input.size, out, 0)
            cipher.doFinal(out, done)
        } catch (e: InvalidCipherTextException) {
            throw GeneralSecurityException("message could not be verified", e)
        }
        n++
        return out
    }
}

/** With a [psk] this is IKpsk2, and without one it is IK. Throws [GeneralSecurityException]. */
internal class NoiseHandshake(
    private val isInitiator: Boolean,
    prologue: ByteArray,
    private val staticKey: ByteArray,
    /** The responder's public key. The responder learns the initiator's from the first message. */
    remoteStatic: ByteArray? = null,
    private val psk: ByteArray? = null,
    private val ephemeralKey: ByteArray = randomBytes(KEY_BYTES),
) {
    private var chainingKey: ByteArray
    private var cipher: CipherState? = null
    private lateinit var remoteEphemeral: ByteArray

    lateinit var remoteStatic: ByteArray
        private set

    var hash: ByteArray
        private set

    init {
        require(isInitiator == (remoteStatic != null)) { "only the initiator knows the other key beforehand" }
        require(psk == null || psk.size == KEY_BYTES) { "wrong secret size" }
        val name = "Noise_IK${if (psk == null) "" else "psk2"}_25519_ChaChaPoly_SHA256".toByteArray()
        hash = if (name.size <= 32) name.copyOf(32) else sha256(name)
        chainingKey = hash
        mixHash(prologue)
        if (remoteStatic != null) this.remoteStatic = remoteStatic
        mixHash(remoteStatic ?: publicKeyOf(staticKey))
    }

    /** `-> e, es, s, ss` */
    fun writeFirst(payload: ByteArray = ByteArray(0)): ByteArray {
        val e = sendEphemeral()
        mixKey(agree(ephemeralKey, remoteStatic))
        val s = seal(publicKeyOf(staticKey))
        mixKey(agree(staticKey, remoteStatic))
        return e + s + seal(payload)
    }

    fun readFirst(message: ByteArray): ByteArray {
        val sealedKeyEnd = KEY_BYTES + KEY_BYTES + TAG_BYTES
        if (message.size < sealedKeyEnd + TAG_BYTES) throw GeneralSecurityException("message is too short")
        receiveEphemeral(message)
        mixKey(agree(staticKey, remoteEphemeral))
        remoteStatic = open(message.copyOfRange(KEY_BYTES, sealedKeyEnd))
        mixKey(agree(staticKey, remoteStatic))
        return open(message.copyOfRange(sealedKeyEnd, message.size))
    }

    /** `<- e, ee, se`, then `psk` when pairing */
    fun writeSecond(payload: ByteArray = ByteArray(0)): ByteArray {
        val e = sendEphemeral()
        mixKey(agree(ephemeralKey, remoteEphemeral))
        mixKey(agree(ephemeralKey, remoteStatic))
        mixSecret()
        return e + seal(payload)
    }

    fun readSecond(message: ByteArray): ByteArray {
        if (message.size < KEY_BYTES + TAG_BYTES) throw GeneralSecurityException("message is too short")
        receiveEphemeral(message)
        mixKey(agree(ephemeralKey, remoteEphemeral))
        mixKey(agree(staticKey, remoteEphemeral))
        mixSecret()
        return open(message.copyOfRange(KEY_BYTES, message.size))
    }

    /** The keys for everything after the handshake: this side's sending one, then its receiving one. */
    fun split(): Pair<CipherState, CipherState> {
        val (first, second) = derive(ByteArray(0), 2)
        val forward = CipherState(first)
        val back = CipherState(second)
        return if (isInitiator) forward to back else back to forward
    }

    private fun sendEphemeral(): ByteArray = publicKeyOf(ephemeralKey).also(::mixEphemeral)

    private fun receiveEphemeral(message: ByteArray) {
        remoteEphemeral = message.copyOf(KEY_BYTES)
        mixEphemeral(remoteEphemeral)
    }

    private fun mixEphemeral(key: ByteArray) {
        mixHash(key)
        if (psk != null) mixKey(key)
    }

    private fun mixSecret() {
        if (psk == null) return
        val (ck, h, k) = derive(psk, 3)
        chainingKey = ck
        mixHash(h)
        cipher = CipherState(k)
    }

    private fun mixKey(input: ByteArray) {
        val (ck, k) = derive(input, 2)
        chainingKey = ck
        cipher = CipherState(k)
    }

    private fun mixHash(data: ByteArray) {
        hash = sha256(hash + data)
    }

    private fun seal(plaintext: ByteArray) = cipher!!.encrypt(plaintext, hash).also(::mixHash)

    private fun open(ciphertext: ByteArray) = cipher!!.decrypt(ciphertext, hash).also { mixHash(ciphertext) }

    /** Noise's HKDF, keyed by the chaining key. */
    private fun derive(input: ByteArray, outputs: Int): List<ByteArray> {
        val temporary = hmac(chainingKey, input)
        var last = ByteArray(0)
        return (1..outputs).map { i -> hmac(temporary, last + i.toByte()).also { last = it } }
    }

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").run {
            init(SecretKeySpec(key, "HmacSHA256"))
            doFinal(data)
        }

    private fun sha256(data: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(data)
}
