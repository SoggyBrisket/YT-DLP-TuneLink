package tunelink.phone

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.security.GeneralSecurityException
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Keeps a text encrypted with a key that can't leave the phone. Exclude the file from backups. */
class SecretFile(private val file: File, private val key: Key) {
    constructor(file: File, keyName: String) : this(file, KeystoreKey(keyName))

    interface Key {
        fun get(): SecretKey
        fun delete()
    }

    val exists: Boolean get() = file.exists()

    /** Null if there is none, or if it can't be opened any more. See [exists]. */
    @Synchronized
    fun read(): String? {
        if (!file.exists()) return null
        return try {
            val data = file.readBytes()
            val cipher = Cipher.getInstance(CIPHER)
            cipher.init(Cipher.DECRYPT_MODE, key.get(), GCMParameterSpec(128, data, 0, IV_BYTES))
            String(cipher.doFinal(data, IV_BYTES, data.size - IV_BYTES), Charsets.UTF_8)
        } catch (_: GeneralSecurityException) {
            null
        } catch (_: IllegalArgumentException) {
            null // cut short
        } catch (_: IOException) {
            null
        }
    }

    /** Null deletes the file and its key. */
    @Synchronized
    fun write(text: String?) {
        if (text == null) {
            file.delete()
            return key.delete()
        }
        val cipher = Cipher.getInstance(CIPHER)
        cipher.init(Cipher.ENCRYPT_MODE, key.get()) // the Keystore insists on choosing the IV
        val sealed = cipher.iv + cipher.doFinal(text.toByteArray())
        val new = File(file.path + ".new")
        new.writeBytes(sealed)
        Files.move(new.toPath(), file.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
    }

    private companion object {
        const val CIPHER = "AES/GCM/NoPadding"
        const val IV_BYTES = 12
    }
}

private class KeystoreKey(private val alias: String) : SecretFile.Key {
    private fun store() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    override fun get(): SecretKey {
        (store().getKey(alias, null) as? SecretKey)?.let { return it }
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

    override fun delete() = store().deleteEntry(alias)
}
