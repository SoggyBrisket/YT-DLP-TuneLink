package tunelink.device

import java.io.File
import java.security.KeyStore
import java.util.concurrent.Callable
import java.util.concurrent.Executors
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import tunelink.context
import tunelink.core.AndroidDatabase
import tunelink.core.AudioFolder
import tunelink.core.Store
import tunelink.link.IdentityFile
import tunelink.song
import tunelink.wifi.wifiAddresses

/** What only Android itself can show: its database, its Keystore, its storage and its network names. */
class PhoneTest {
    private val folder = File(context.filesDir, "phone-test")
    private val keystore get() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    @Before
    fun clean() {
        folder.deleteRecursively()
        folder.mkdirs()
        keystore.deleteEntry(ALIAS)
        context.deleteDatabase("phone-test.db")
    }

    @After
    fun removeKey() = keystore.deleteEntry(ALIAS)

    @Test
    fun databaseKeepsEveryKindOfValue() {
        val bytes = ByteArray(256) { it.toByte() }
        AndroidDatabase(context, "phone-test.db").use { db ->
            db.execute("CREATE TABLE t (n INTEGER, s TEXT, b BLOB)")
            db.execute("INSERT INTO t VALUES (?,?,?)", Long.MAX_VALUE, "a 'quote' \ud83c\udfb5", bytes)
        }
        AndroidDatabase(context, "phone-test.db").use { db ->
            val row = db.query("SELECT n, s, b FROM t WHERE n=?", Long.MAX_VALUE) { Triple(it.long(0), it.string(1), it.bytes(2)) }.single()
            assertEquals(Long.MAX_VALUE, row.first)
            assertEquals("a 'quote' \ud83c\udfb5", row.second)
            assertArrayEquals(bytes, row.third)
        }
    }

    @Test
    fun databaseUndoesAFailedTransaction() = AndroidDatabase(context, "phone-test.db").use { db ->
        db.execute("CREATE TABLE t (n INTEGER)")
        assertThrows(IllegalStateException::class.java) {
            db.transaction { db.execute("INSERT INTO t VALUES (1)"); error("stop") }
        }
        assertEquals(0L, db.query("SELECT count(*) FROM t") { it.long(0) }.single())
    }

    @Test
    fun libraryWorksFromSeveralThreads() = Store(AndroidDatabase(context, "phone-test.db")).use { store ->
        val pool = Executors.newFixedThreadPool(4)
        val work = (0..3).map { t ->
            Callable { repeat(25) { store.addTrack(song(t * 100 + it)); store.like(song(t * 100 + it).id); store.tracks() } }
        }
        pool.invokeAll(work).forEach { it.get() }
        pool.shutdown()
        assertEquals(100, store.tracks().size)
        assertEquals(100, store.scores().size)
    }

    @Test
    fun identityIsKeptByTheKeystore() {
        val file = File(folder, "identity")
        val first = IdentityFile(file).loadOrCreate()
        assertArrayEquals(first.privateKey, IdentityFile(file).loadOrCreate().privateKey)
        assertFalse(file.readBytes().toList().windowed(32).contains(first.privateKey.toList()))
        assertNull("the wrapping key can leave the phone", keystore.getKey(ALIAS, null).encoded)
    }

    @Test
    fun identityIsReplacedWhenTheKeystoreKeyIsGone() {
        val file = File(folder, "identity")
        val first = IdentityFile(file).loadOrCreate()
        keystore.deleteEntry(ALIAS) // as after a move to another phone
        val second = IdentityFile(file).loadOrCreate()
        assertFalse(first.publicKey.contentEquals(second.publicKey))
        assertArrayEquals(second.publicKey, IdentityFile(file).loadOrCreate().publicKey)
    }

    @Test
    fun identityIsReplacedWhenItsFileIsDamaged() {
        val file = File(folder, "identity")
        val first = IdentityFile(file).loadOrCreate()
        file.writeBytes(file.readBytes().also { it[20] = (it[20] + 1).toByte() })
        assertFalse(first.publicKey.contentEquals(IdentityFile(file).loadOrCreate().publicKey))
        file.writeBytes(ByteArray(3))
        IdentityFile(file).loadOrCreate()
        assertEquals(60L, file.length())
    }

    @Test
    fun audioFolderAdoptsADownload() = Store(AndroidDatabase(context, "phone-test.db")).use { store ->
        store.addTrack(song(1))
        val audio = AudioFolder(File(folder, "audio"), store)
        val download = File(audio.root, "download").apply { writeBytes(ByteArray(100_000) { it.toByte() }) }
        audio.adopt(song(1).id, download, "audio/mp4")
        assertEquals(100_000L, audio.find(song(1).id)!!.length())
        assertFalse(download.exists())
    }

    @Test
    fun wifiAddressIsFound() {
        val found = wifiAddresses()
        assertTrue("no Wi-Fi address among ${java.net.NetworkInterface.getNetworkInterfaces()?.toList()}", found.isNotEmpty())
    }

    private companion object {
        const val ALIAS = "tunelink-identity"
    }
}
