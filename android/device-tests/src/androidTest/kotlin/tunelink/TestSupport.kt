package tunelink

import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import java.util.UUID
import java.util.concurrent.TimeUnit
import tunelink.core.AndroidDatabase
import tunelink.core.Database
import tunelink.core.Track

val context get() = InstrumentationRegistry.getInstrumentation().targetContext!!

fun song(n: Int) = Track("yt:" + "%011d".format(n), "Song $n", listOf("Artist"))

fun waitFor(what: String, condition: () -> Boolean) {
    val end = System.nanoTime() + TimeUnit.SECONDS.toNanos(10)
    while (!condition()) {
        check(System.nanoTime() < end) { "timed out waiting for: $what" }
        Thread.sleep(10)
    }
}

/** Core's tests ask for a TestDatabase. Here they get the phone's own. */
@Suppress("TestFunctionName")
fun TestDatabase(path: String = File(context.cacheDir, "${UUID.randomUUID()}.db").path): Database =
    AndroidDatabase(context, path)

fun File.copyDatabaseTo(target: File): File {
    val log = File("$path-wal")
    if (log.exists()) log.copyTo(File("$target-wal"))
    return copyTo(target)
}

/** Stands in for the repository's folder: the shared vectors travel inside the test app. */
val repo: File by lazy {
    val root = File(context.cacheDir, "repo")
    val assets = InstrumentationRegistry.getInstrumentation().context.assets
    File(root, "protocol").mkdirs()
    for (name in listOf("lyrics-vectors.json", "noise-vectors.json", "restore-vectors.json", "score-vectors.json")) {
        assets.open(name).use { from -> File(root, "protocol/$name").outputStream().use { from.copyTo(it) } }
    }
    root
}
