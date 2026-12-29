package tunelink

import java.io.File
import java.nio.file.Files
import java.sql.Connection
import java.sql.DriverManager
import java.sql.PreparedStatement
import java.sql.ResultSet
import java.util.concurrent.TimeUnit
import tunelink.core.Database
import tunelink.core.Json
import tunelink.core.Track
import tunelink.core.asObject

fun song(n: Int) = Track("yt:" + "%011d".format(n), "Song $n", listOf("Artist"))

fun waitFor(what: String, condition: () -> Boolean) {
    val end = System.nanoTime() + TimeUnit.SECONDS.toNanos(10)
    while (!condition()) {
        check(System.nanoTime() < end) { "timed out waiting for: $what" }
        Thread.sleep(10)
    }
}

/** Plays the part of AndroidDatabase, with the SQLite version that Android 8 has. */
class TestDatabase(path: String = ":memory:") : Database {
    val connection: Connection = DriverManager.getConnection("jdbc:sqlite:$path")

    override fun execute(sql: String, vararg values: Any) =
        connection.prepareStatement(sql).use { it.bind(values).executeUpdate(); Unit }

    override fun <T> query(sql: String, vararg values: Any, read: (Database.Row) -> T): List<T> {
        require(values.none { it is ByteArray }) { "Android can't search by bytes" }
        return connection.prepareStatement(sql).use { statement ->
            // Android sends every search value as text.
            val rows = statement.bind(Array(values.size) { values[it].toString() }).executeQuery()
            buildList { while (rows.next()) add(read(TestRow(rows))) }
        }
    }

    override fun <T> transaction(block: () -> T): T {
        check(connection.autoCommit) { "transaction inside a transaction" }
        connection.autoCommit = false
        try {
            return block().also { connection.commit() }
        } catch (e: Throwable) {
            connection.rollback()
            throw e
        } finally {
            connection.autoCommit = true
        }
    }

    override fun close() = connection.close()

    private fun PreparedStatement.bind(values: Array<out Any>) = apply {
        values.forEachIndexed { i, v -> if (v is ByteArray) setBytes(i + 1, v) else setObject(i + 1, v) }
    }

    private companion object {
        init {
            // This old driver deletes the library file that another test process is about to load.
            val own = Files.createTempDirectory("sqlite").toFile().apply { deleteOnExit() }
            System.setProperty("org.sqlite.tmpdir", own.path)
        }
    }

    private class TestRow(private val rows: ResultSet) : Database.Row {
        override fun string(column: Int): String = rows.getString(column + 1)
        override fun long(column: Int) = rows.getLong(column + 1)
        override fun bytes(column: Int): ByteArray = rows.getBytes(column + 1)
    }
}

/** The PC's Python code in its own process. See pc_peer.py for the commands. */
class PythonPeer : AutoCloseable {
    private val process: Process = run {
        val repo = System.getProperty("tunelink.repo")
        val script = "$repo/android/core/src/test/python/pc_peer.py"
        ProcessBuilder(System.getProperty("tunelink.python"), script)
            .apply { environment()["PYTHONPATH"] = "$repo/pc/src" }
            .redirectError(ProcessBuilder.Redirect.INHERIT)
            .start()
    }
    private val input = process.outputStream.bufferedWriter()
    private val output = process.inputStream.bufferedReader()

    @Synchronized
    fun call(command: String, vararg arguments: Pair<String, Any?>): Any? {
        input.write(Json.write(mapOf("do" to command, *arguments)) + "\n")
        input.flush()
        val line = output.readLine() ?: error("the Python side ended; see android/README.md for what it needs")
        val answer = Json.parse(line).asObject()!!
        answer["error"]?.let { throw PythonError(it as String, answer["text"] as? String) }
        return answer["ok"]
    }

    override fun close() {
        input.close()
        process.waitFor(5, TimeUnit.SECONDS)
        process.destroyForcibly()
    }
}

class PythonError(val type: String, text: String?) : Exception("$type: $text")

val repo = File(System.getProperty("tunelink.repo"))
