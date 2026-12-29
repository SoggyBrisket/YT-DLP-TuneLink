package tunelink.link

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.security.InvalidKeyException
import java.security.KeyStore
import javax.crypto.AEADBadTagException
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Keeps this device's key in [file], encrypted with a key that can't leave the phone.
 * Put the file in the app's private storage and exclude it from Android's backups.
 */
class IdentityFile(private val file: File, private val wrappingKey: () -> SecretKey = ::keystoreKey) {
    /**
     * Makes a new identity the first time, and also if the old one can't be opened any more, for
     * example after a move to another phone. Paired devices then have to be paired again.
     */
    @Synchronized
    fun loadOrCreate(): Identity = load() ?: Identity.generate().also(::save)

    private fun load(): Identity? {
        if (!file.exists()) return null
        val data = file.readBytes()
        if (data.size != IV_BYTES + KEY_BYTES + 16) return null
        return try {
            val cipher = Cipher.getInstance(CIPHER)
            cipher.init(Cipher.DECRYPT_MODE, wrappingKey(), GCMParameterSpec(128, data, 0, IV_BYTES))
            Identity(cipher.doFinal(data, IV_BYTES, data.size - IV_BYTES))
        } catch (_: AEADBadTagException) {
            null
        } catch (_: InvalidKeyException) {
            null
        }
    }

    private fun save(identity: Identity) {
        val cipher = Cipher.getInstance(CIPHER)
        cipher.init(Cipher.ENCRYPT_MODE, wrappingKey()) // the Keystore insists on choosing the IV
        val sealed = cipher.iv + cipher.doFinal(identity.privateKey)
        val new = File(file.path + ".new")
        new.writeBytes(sealed)
        Files.move(new.toPath(), file.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
    }

    private companion object {
        const val CIPHER = "AES/GCM/NoPadding"
        const val IV_BYTES = 12
    }
}

private fun keystoreKey(): SecretKey {
    val alias = "tunelink-identity"
    val keystore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
    (keystore.getKey(alias, null) as? SecretKey)?.let { return it }
    val purposes = KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
    return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").run {
        init(
            KeyGenParameterSpec.Builder(alias, purposes)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build(),
        )
        generateKey()
    }
}
