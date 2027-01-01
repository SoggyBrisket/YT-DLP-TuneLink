package tunelink.link

import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.util.PriorityQueue
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.Semaphore
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.thread
import kotlin.concurrent.withLock
import tunelink.core.AudioFile
import tunelink.core.AudioFolder
import tunelink.core.CoverFile
import tunelink.core.CoverFolder
import tunelink.core.Extra
import tunelink.core.InvalidRecord
import tunelink.core.Json
import tunelink.core.JsonException
import tunelink.core.LargeRemoval
import tunelink.core.Known
import tunelink.core.Lyrics
import tunelink.core.Peer
import tunelink.core.PullAgain
import tunelink.core.Record
import tunelink.core.Removals
import tunelink.core.Store
import tunelink.core.asObject
import tunelink.core.characters
import tunelink.core.firstCharacters

/** The other device broke the rules of docs/protocol.md, or a copied song arrived damaged. */
class ProtocolError(message: String, cause: Throwable? = null) : IOException(message, cause)

/** The other device answered that it can't do this, for example because the song is gone. */
class RemoteError(reason: String) : IOException(reason)

/** Turns an open connection into a [LinkSession]. Both calls block for up to 15 seconds. */
class LinkConnector(
    private val identity: Identity,
    private val store: Store,
    private val audio: AudioFolder,
    /** What the other device will call this one. */
    private val deviceName: String,
) {
    /** The first time, with a scanned code. Saves the other device. Throws [HandshakeFailed]. */
    fun pair(stream: ByteStream, code: PairingCode): LinkSession {
        val session = open(SecureChannel.pair(stream, identity, code), stream.isNetwork)
        store.addPeer(session.peer)
        return session
    }

    /** Joins a device from [Store.peers]. Throws [HandshakeFailed]. */
    fun reconnect(stream: ByteStream, peer: Peer): LinkSession =
        open(SecureChannel.reconnect(stream, identity, peer.publicKey), stream.isNetwork)

    /**
     * Lets [peer] in over Wi-Fi, where it connects to this device. [accept] is asked once it is proven to
     * be [peer] and not a replay. Nothing changes and no hello is sent before that.
     */
    internal fun answer(stream: ByteStream, peer: Peer, accept: () -> Boolean): LinkSession =
        SecureChannel.answer(stream, identity, peer.publicKey).orClose { channel ->
            val (caller, knowsExtras) = readHello(channel)
            val isPaired = store.peers().any { it.publicKey.contentEquals(peer.publicKey) }
            if (!isPaired || !accept()) throw LinkClosed("no longer wanted")
            channel.send(hello())
            LinkSession(channel, caller, store, audio, knowsExtras, isNetwork = true)
        }

    private fun open(channel: SecureChannel, isNetwork: Boolean): LinkSession = channel.orClose {
        channel.send(hello())
        // Only sent once the other side has accepted this device.
        val (peer, knowsExtras) = readHello(channel)
        LinkSession(channel, peer, store, audio, knowsExtras, isNetwork)
    }

    private fun hello() = encode(
        "hello", "v" to 1, "device_id" to store.deviceId, "name" to displayName(deviceName), "extras" to EXTRAS,
    )

    private fun SecureChannel.orClose(block: (SecureChannel) -> LinkSession): LinkSession = try {
        block(this)
    } catch (e: IOException) {
        close()
        throw HandshakeFailed(e)
    }

    /** The other device, and whether it answers questions about covers and lyrics. */
    private fun readHello(channel: SecureChannel): Pair<Peer, Boolean> {
        val m = decode(channel.receive())
        val id = m["device_id"] as? String
        val name = m["name"] as? String
        if (m["t"] != "hello" || id == null || name == null || id.isEmpty() || id.characters > 64) {
            throw ProtocolError("expected a hello")
        }
        val extras = m["extras"]
        val knowsExtras = extras is Long && extras >= EXTRAS // 0.1 doesn't, and would leave us waiting
        return Peer(channel.peerKey, id, displayName(name), System.currentTimeMillis() / 1000) to knowsExtras
    }
}

/**
 * One live connection to a paired device.
 *
 * Everything is a pull: each side asks for what it lacks, so sync and streaming work the same in both
 * directions, and an interrupted copy continues where it stopped. One writer sends a single small
 * frame at a time, most urgent first, so music keeps playing during a big sync.
 *
 * Set the callbacks, then call [start]. The callbacks run one at a time on their own thread and may
 * call this class. Calls that ask the other device block until it answers, may come from any thread,
 * and stop when their thread is interrupted. They throw [IOException] when something goes wrong:
 * [LinkClosed], [RemoteError] or [ProtocolError].
 */
class LinkSession internal constructor(
    private val channel: SecureChannel,
    val peer: Peer,
    private val store: Store,
    private val audio: AudioFolder,
    private val knowsExtras: Boolean = false,
    /** Over the home network, not Bluetooth. */
    internal val isNetwork: Boolean,
) : AutoCloseable {
    /** Something changed on the other device. Call [syncLibrary] when it suits. */
    @Volatile var onLibraryChanged: () -> Unit = {}

    /** Something about what the other device plays: docs/protocol.md, Remote control. */
    @Volatile var onRemote: (Map<String, Any?>) -> Unit = {}

    /** The link has ended. Called once. */
    @Volatile var onClosed: () -> Unit = {}

    /** For WifiLinks: the other device asks for Wi-Fi, and the link has ended (before [onClosed]). */
    @Volatile internal var onWifiWanted: () -> Unit = {}
    @Volatile internal var onEnded: () -> Unit = {}

    private sealed interface Answer
    private class Message(val fields: Map<String, Any?>) : Answer
    private class Audio(val offset: Long, val data: ByteArray) : Answer
    private object Lost : Answer

    private class Job(val priority: Priority, val order: Long, val req: Long?, val frames: Iterator<ByteArray>) :
        Comparable<Job> {
        var cancelled = false
        override fun compareTo(other: Job) = compareValuesBy(this, other, { it.priority }, { it.order })
    }

    private enum class Priority { CONTROL, PLAYING, LIBRARY, BULK }

    private val closed = AtomicBoolean()
    private val requests = AtomicLong()
    private val waiting = ConcurrentHashMap<Long, LinkedBlockingQueue<Answer>>()

    // The other side closes the link at 32 open requests, and may count a finished one a little longer.
    private val requestSlots = Semaphore(16, true)

    private val jobsLock = ReentrantLock()
    private val jobsReady = jobsLock.newCondition()
    private val jobs = PriorityQueue<Job>()
    private var jobOrder = 0L

    private val syncLock = ReentrantLock()
    private val extrasLock = ReentrantLock()

    // What the other device has, as far as it has said. Guarded by extrasLock.
    private val extras = HashMap<String, Extra>()
    private var extrasRev = 0L
    private val changeAnnounced = AtomicBoolean()
    private val wifiAnnounced = AtomicBoolean()
    private val callbacks = Executors.newSingleThreadExecutor { Thread(it, "link-callbacks").apply { isDaemon = true } }

    init {
        channel.closeWhenSilentFor(if (isNetwork) WIFI_SILENCE_SECONDS else SILENCE_SECONDS)
    }

    fun start(): LinkSession {
        thread(name = "link-read", isDaemon = true, block = ::readLoop)
        thread(name = "link-write", isDaemon = true, block = ::writeLoop)
        return this
    }

    val isClosed: Boolean get() = closed.get()

    override fun close() {
        if (!closed.compareAndSet(false, true)) return
        channel.close()
        waiting.values.forEach { it.put(Lost) }
        jobsLock.withLock { jobsReady.signalAll() }
        callbacks.execute {
            onEnded()
            onClosed()
        }
        callbacks.shutdown() // still runs what is queued
    }

    /** Forgets the device, tells it to forget this one, and closes the link. */
    fun unpair() {
        store.removePeer(peer)
        try {
            channel.send(encode("unpaired"))
        } catch (_: LinkClosed) {
            // It will be refused the next time it connects.
        }
        close()
    }

    // --- asking the other device -----------------------------------------------------------

    /** Tells the other device to pull. Call it after this library changed. */
    fun notifyLibraryChanged() = send(encode("library.changed"))

    /** One of the messages of the remote control. Doesn't wait. */
    fun sendRemote(type: String, vararg fields: Pair<String, Any?>) = send(encode("remote.$type", *fields))

    /** To the plugin with this id on the other device. Doesn't wait. */
    fun sendPlugin(plugin: String, data: Map<String, Any?>) = send(encode("plugin", "plugin" to plugin, "data" to data))

    /** The lyrics that the other device has. Throws [RemoteError] if there are none. */
    fun lyrics(trackId: String): Lyrics? = readLyrics(trackId)

    /** Where this device can be reached over Wi-Fi for the next seconds. */
    internal fun offerWifi(hosts: List<String>, port: Int) =
        send(encode("wifi.offer", "hosts" to hosts, "port" to port))

    /**
     * Pulls the other device's changes into this library. For a full sync, the other device pulls too.
     *
     * Throws [LargeRemoval], with nothing applied, if the changes would remove a lot. Show the person
     * what, and call again with [allowLargeRemoval] if they agree. [InvalidRecord] means the other
     * device sent something this version can't accept; nothing was applied then either.
     */
    fun syncLibrary(allowLargeRemoval: Boolean = false): Removals = syncLock.withLock {
        try {
            pull(allowLargeRemoval)
        } catch (_: PullAgain) {
            pull(allowLargeRemoval)
        }
    }

    private fun pull(allowLargeRemoval: Boolean): Removals {
        val records = ArrayList<Any?>()
        val known = store.known()
        val end = ask("sync.get", "vv" to known.vv, "marks" to known.marks) { answer ->
            val m = answer.message("sync.part", "sync.end")
            if (m["t"] == "sync.end") return@ask m
            records.addAll(m["records"] as? List<*> ?: throw ProtocolError("bad library part"))
            null
        }
        if (end["count"] != records.size.toLong()) throw ProtocolError("some library changes went missing")
        return store.merge(records.map(Record::parse), Known.parse(end["vv"], end["marks"]), allowLargeRemoval)
    }

    /** All audio the other device has. */
    fun remoteFiles(): List<AudioFile> {
        val found = ArrayList<AudioFile>()
        ask("files.get") { answer ->
            val m = answer.message("files.part", "files.end")
            (m["files"] as? List<*>)?.mapTo(found, ::remoteFile)
            m.takeIf { it["t"] == "files.end" }
        }
        return found
    }

    /** Audio the other device has for songs in this library that this device can't play yet. */
    fun missingFiles(): List<AudioFile> {
        val wanted = store.tracks().mapTo(HashSet()) { it.id }
        return remoteFiles().filter { it.trackId in wanted && audio.find(it.trackId) == null }
    }

    /**
     * Part of a file on the other device: up to [length] bytes, but at most [MAX_RANGE]. Empty at the
     * end of the file. For streaming and seeking.
     */
    fun read(f: AudioFile, offset: Long, length: Int): ByteArray = read(f, offset, length, playing = true)

    private fun read(f: AudioFile, offset: Long, length: Int, playing: Boolean): ByteArray {
        val size = minOf(length.toLong(), f.size - offset, MAX_RANGE.toLong()).toInt()
        if (size <= 0) return ByteArray(0)
        val got = ByteArray(size)
        var done = 0
        return ask(
            "file.get", "track_id" to f.trackId, "sha256" to f.sha256,
            "offset" to offset, "length" to size, "playing" to playing,
        ) { part ->
            if (part !is Audio) throw ProtocolError("expected audio data")
            if (part.offset != offset + done || part.data.size > size - done) {
                throw ProtocolError("audio data out of order")
            }
            part.data.copyInto(got, done)
            done += part.data.size
            got.takeIf { done == size }
        }
    }

    /**
     * Copies a whole file here, continuing an earlier attempt. Interrupt the thread to stop; what has
     * arrived is kept for next time. One copy runs at a time and others wait.
     */
    fun copyFile(f: AudioFile, onProgress: (done: Long, total: Long) -> Unit = { _, _ -> }): AudioFile =
        copyFile(f, onProgress) { false }!!

    /** Null if [moveOn] said to continue the copy over another link. */
    internal fun copyFile(f: AudioFile, onProgress: (Long, Long) -> Unit, moveOn: () -> Boolean): AudioFile? {
        audio.copyLock.lockInterruptibly()
        try {
            store.file(f.trackId)?.let { if (it.sha256 == f.sha256 && audio.find(f.trackId) != null) return it }
            val part = audio.partFor(f)
            if (part.length() > f.size) part.delete()
            var done = part.length()
            if (audio.root.usableSpace < f.size - done + SPARE_BYTES) {
                throw IOException("not enough free space for this song")
            }
            FileOutputStream(part, true).use { out ->
                while (done < f.size) {
                    if (moveOn()) return null
                    val data = read(f, done, BULK_RANGE, playing = false)
                    out.write(data)
                    done += data.size
                    onProgress(done, f.size)
                }
            }
            if (part.inputStream().use(AudioFolder::sha256) != f.sha256) {
                part.delete()
                throw ProtocolError("the copied file did not match the original")
            }
            return audio.adopt(f.trackId, part, f.mime)
        } finally {
            audio.copyLock.unlock()
        }
    }

    // --- covers and lyrics -----------------------------------------------------------------

    /** [came] says how many came, [isMore] whether time ran out before all did: then call again. */
    class ExtrasSync(val came: Int, val isMore: Boolean)

    /** Brings covers and lyrics that the other device has and songs in this library lack. */
    fun syncExtras(millis: Long = 3000): ExtrasSync = extrasLock.withLock {
        if (!knowsExtras) return ExtrasSync(0, false)
        val end = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(millis)
        var came = 0
        listExtras()
        val words = store.lyricsKinds()
        val covers = audio.covers.all()
        for (track in store.tracks()) {
            val extra = extras[track.id] ?: continue
            val cover = extra.cover?.takeIf { track.id !in covers }
            val mine = words[track.id]
            val wantsLyrics = extra.lyrics != null &&
                (mine == null || (mine == Lyrics.PLAIN && extra.lyrics == Lyrics.TIMED))
            if (cover == null && !wantsLyrics) continue
            if (System.nanoTime() >= end) return ExtrasSync(came, true)
            try {
                if (cover != null) {
                    if (!audio.covers.share(track.id, cover.sha256)) audio.covers.adopt(track.id, readCover(cover))
                    came++
                }
                if (wantsLyrics) {
                    readLyrics(track.id)?.let {
                        store.setLyrics(track.id, it)
                        came++
                    }
                }
            } catch (_: RemoteError) {
                // It is gone meanwhile.
            }
            // Once is enough on this link, also if it was refused or didn't arrive whole.
            extras -= track.id
        }
        return ExtrasSync(came, false)
    }

    private fun listExtras() {
        val end = ask("extras.get", "after" to extrasRev) { answer ->
            val m = answer.message("extras.part", "extras.end")
            for (value in m["extras"] as? List<*> ?: emptyList<Any?>()) {
                val e = remoteExtra(value)
                val old = extras[e.trackId]
                extras[e.trackId] = Extra(e.trackId, e.cover ?: old?.cover, e.lyrics ?: old?.lyrics)
            }
            m.takeIf { it["t"] == "extras.end" }
        }
        extrasRev = end.long("rev")
    }

    private fun readCover(c: CoverFile): ByteArray {
        val got = ByteArray(c.size.toInt())
        var done = 0
        val data = ask("cover.get", "sha256" to c.sha256) { part ->
            if (part !is Audio) throw ProtocolError("expected a picture")
            if (part.offset != done.toLong() || part.data.isEmpty() || part.data.size > got.size - done) {
                throw ProtocolError("picture out of order")
            }
            part.data.copyInto(got, done)
            done += part.data.size
            got.takeIf { done == got.size }
        }
        if (AudioFolder.sha256(data.inputStream()) != c.sha256 || CoverFolder.pictureType(data) != c.mime) {
            throw RemoteError("the picture is not what was announced")
        }
        return data
    }

    private fun readLyrics(trackId: String): Lyrics? {
        val m = ask("lyrics.get", "track_id" to trackId) { it.message("lyrics") }
        val text = m["text"] as? String
        val timed = m["timed"] as? Boolean
        val source = m["source"] as? String
        if (text == null || timed == null || source == null) throw ProtocolError("bad lyrics")
        return Lyrics(text, timed, source).checked()
    }

    /** Sends a request and hands each answer to [read] until that returns a result. */
    private fun <T : Any> ask(type: String, vararg fields: Pair<String, Any?>, read: (Answer) -> T?): T {
        requestSlots.acquire()
        val req = requests.incrementAndGet()
        val answers = LinkedBlockingQueue<Answer>()
        waiting[req] = answers
        var finished = false
        try {
            if (isClosed) throw LinkClosed("not connected")
            send(encode(type, "req" to req, *fields))
            while (true) {
                val answer = answers.poll(REPLY_SECONDS, TimeUnit.SECONDS)
                    ?: throw LinkClosed("the other device stopped answering")
                if (answer is Lost) throw LinkClosed("the link was lost")
                if (answer is Message && answer.fields["t"] == "error") {
                    finished = true
                    throw RemoteError((answer.fields["reason"] as? String).orEmpty().firstCharacters(200))
                }
                read(answer)?.let {
                    finished = true
                    return it
                }
            }
        } finally {
            waiting.remove(req)
            if (!finished && !isClosed) send(encode("cancel", "req" to req))
            requestSlots.release()
        }
    }

    private fun Answer.message(vararg types: String): Map<String, Any?> =
        (this as? Message)?.fields?.takeIf { it["t"] in types } ?: throw ProtocolError("unexpected answer")

    // --- sending ---------------------------------------------------------------------------

    private fun send(frame: ByteArray) = addJob(Priority.CONTROL, null, iterator { yield(frame) })

    private fun addJob(priority: Priority, req: Long?, frames: Iterator<ByteArray>) = jobsLock.withLock {
        jobs += Job(priority, jobOrder++, req, frames)
        jobsReady.signal()
    }

    /** The most urgent frame, or null if there was nothing to send for a while. */
    private fun nextFrame(): ByteArray? = jobsLock.withLock {
        var patience = TimeUnit.SECONDS.toNanos(PING_SECONDS)
        while (!isClosed) {
            val job = jobs.poll()
            if (job == null) {
                if (patience <= 0) return null
                patience = jobsReady.awaitNanos(patience)
            } else if (!job.cancelled && job.frames.hasNext()) {
                val frame = job.frames.next()
                jobs += job
                return frame
            }
        }
        throw LinkClosed("the link is closed")
    }

    private fun writeLoop() = untilClosed { channel.send(nextFrame() ?: encode("ping")) }

    // --- receiving -------------------------------------------------------------------------

    private fun readLoop() = untilClosed { receive(channel.receive()) }

    private fun untilClosed(step: () -> Unit) {
        try {
            while (!isClosed) step()
        } catch (_: Exception) {
            // Lost, or the other side sent something malformed. Either way the link is over.
        } finally {
            close()
        }
    }

    private fun receive(frame: ByteArray) {
        if (frame.isNotEmpty() && frame[0] == AUDIO) {
            if (frame.size < AUDIO_HEADER) throw ProtocolError("short audio frame")
            val header = ByteBuffer.wrap(frame, 1, AUDIO_HEADER - 1)
            val req = header.getInt().toLong() and 0xFFFFFFFFL
            // An answer to a request that was cancelled meanwhile is normal, and dropped.
            waiting[req]?.put(Audio(header.getLong(), frame.copyOfRange(AUDIO_HEADER, frame.size)))
            return
        }
        val m = decode(frame)
        when (m["t"]) {
            "sync.part", "sync.end", "files.part", "files.end", "extras.part", "extras.end", "lyrics", "error" ->
                waiting[m.long("req")]?.put(Message(m))
            "library.changed" -> announce(changeAnnounced) { onLibraryChanged() }
            "remote.now", "plugin" -> callbacks.execute { onRemote(m) }
            "wifi.want" -> announce(wifiAnnounced) { onWifiWanted() }
            "unpaired" -> {
                store.removePeer(peer)
                close()
            }
            "cancel" -> {
                val req = m.long("req")
                jobsLock.withLock { jobs.filter { it.req == req }.forEach { it.cancelled = true } }
            }
            "sync.get", "files.get", "file.get", "extras.get", "cover.get", "lyrics.get" -> serve(m)
            // Anything else is from a newer version: ignore it.
        }
    }

    private fun announce(waiting: AtomicBoolean, callback: () -> Unit) {
        if (!waiting.compareAndSet(false, true)) return // one is already waiting to run
        callbacks.execute {
            waiting.set(false)
            callback()
        }
    }

    private fun serve(m: Map<String, Any?>) {
        val req = m.long("req")
        if (req !in 1..0xFFFFFFFFL) throw ProtocolError("bad request number")
        if (jobsLock.withLock { jobs.count { it.req != null } } >= MAX_REQUESTS) {
            throw ProtocolError("too many requests at once")
        }
        when (m["t"]) {
            "sync.get" -> {
                val batch = store.changesSince(Known.parse(m["vv"], m["marks"]))
                val end = encode(
                    "sync.end", "req" to req, "count" to batch.records.size,
                    "vv" to batch.known.vv, "marks" to batch.known.marks,
                )
                val parts = batches("sync.part", req, "records", batch.records.asSequence().map { it.toJson() })
                addJob(Priority.LIBRARY, req, (parts + end).iterator())
            }
            "files.get" -> {
                val files = store.files().filter { audio.find(it.trackId) != null }.asSequence().map {
                    mapOf("track_id" to it.trackId, "size" to it.size, "sha256" to it.sha256, "mime" to it.mime)
                }
                val end = encode("files.end", "req" to req)
                addJob(Priority.LIBRARY, req, (batches("files.part", req, "files", files) + end).iterator())
            }
            "extras.get" -> {
                val (found, rev) = store.extrasAfter(m["after"]?.let { m.long("after") } ?: 0)
                val rows = found.asSequence().map { extraRow(it, audio.covers.fileOf(it.cover) != null) }
                val end = encode("extras.end", "req" to req, "rev" to rev)
                addJob(Priority.LIBRARY, req, (batches("extras.part", req, "extras", rows) + end).iterator())
            }
            "cover.get" -> {
                val sha256 = m["sha256"] as? String ?: throw ProtocolError("bad sha256")
                val file = audio.covers.byPicture(sha256)
                if (file == null) refuse(req, "this picture is not on the device")
                else addJob(Priority.BULK, req, audioFrames(file, req, 0, file.length()))
            }
            "lyrics.get" -> {
                val lyrics = store.lyrics(m["track_id"] as? String ?: throw ProtocolError("bad track_id"))
                if (lyrics == null) return refuse(req, "no lyrics for this song")
                val answer = encode(
                    "lyrics", "req" to req,
                    "text" to lyrics.text, "timed" to lyrics.timed, "source" to lyrics.source,
                )
                addJob(Priority.LIBRARY, req, iterator { yield(answer) })
            }
            else -> serveFile(req, m)
        }
    }

    private fun refuse(req: Long, reason: String) = send(encode("error", "req" to req, "reason" to reason))

    private fun serveFile(req: Long, m: Map<String, Any?>) {
        val offset = m.long("offset")
        val length = m.long("length")
        val trackId = m["track_id"] as? String ?: throw ProtocolError("bad track_id")
        val f = store.file(trackId)
        val file = audio.find(trackId)
        if (f == null || file == null || f.sha256 != m["sha256"]) {
            refuse(req, "this song is not on the device")
        } else if (offset < 0 || length !in 1..MAX_RANGE || offset > f.size - length) {
            refuse(req, "bad range")
        } else {
            val priority = if (m["playing"] == true) Priority.PLAYING else Priority.BULK
            addJob(priority, req, audioFrames(file, req, offset, length))
        }
    }

    companion object {
        /** The most that one [read] returns. */
        const val MAX_RANGE = 1024 * 1024
        private const val BULK_RANGE = 256 * 1024
        private const val SPARE_BYTES = 100L * 1024 * 1024
        private const val MAX_REQUESTS = 32
        private const val PING_SECONDS = 15L
        private const val SILENCE_SECONDS = 45L
        private const val REPLY_SECONDS = 60L
    }
}

/** In the hello: covers and lyrics can be asked for. */
private const val EXTRAS = 1
private const val JSON: Byte = 0
private const val AUDIO: Byte = 1
private const val AUDIO_HEADER = 1 + 4 + 8
private const val WIFI_SILENCE_SECONDS = 20L // must exceed the 15 seconds between pings
private const val CHUNK = 16 * 1024
private const val BATCH_BYTES = 24 * 1024
private const val MAX_FILE = 2L * 1024 * 1024 * 1024
private val SHA256 = Regex("[0-9a-f]{64}")

private fun encode(type: String, vararg fields: Pair<String, Any?>): ByteArray =
    byteArrayOf(JSON) + Json.write(mapOf("t" to type, *fields)).toByteArray()

private fun decode(frame: ByteArray): Map<String, Any?> {
    if (frame.isEmpty() || frame[0] != JSON) throw ProtocolError("expected a message")
    val message = try {
        // Unlike String(), this refuses broken UTF-8 instead of replacing it.
        Json.parse(Charsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(frame, 1, frame.size - 1)).toString())
    } catch (e: JsonException) {
        throw ProtocolError("message is not JSON", e)
    }
    return message.asObject()?.takeIf { it["t"] is String } ?: throw ProtocolError("message has no type")
}

private fun Map<String, Any?>.long(name: String) = this[name] as? Long ?: throw ProtocolError("bad $name")

private fun batches(type: String, req: Long, key: String, rows: Sequence<Map<String, Any?>>) = sequence {
    var batch = ArrayList<Map<String, Any?>>()
    var size = 0
    for (row in rows) {
        val cost = Json.write(row).toByteArray().size
        if (batch.isNotEmpty() && size + cost > BATCH_BYTES) {
            yield(encode(type, "req" to req, key to batch))
            batch = ArrayList()
            size = 0
        }
        batch += row
        size += cost
    }
    if (batch.isNotEmpty()) yield(encode(type, "req" to req, key to batch))
}

/** Opens the file for each frame, so that nothing stays open when the request is cancelled. */
private fun audioFrames(file: File, req: Long, offset: Long, length: Long) = iterator {
    var at = offset
    val end = offset + length
    while (at < end) {
        val data = ByteArray(minOf(CHUNK.toLong(), end - at).toInt())
        try {
            RandomAccessFile(file, "r").use {
                it.seek(at)
                it.readFully(data)
            }
        } catch (_: IOException) {
            yield(encode("error", "req" to req, "reason" to "the song could not be read"))
            return@iterator
        }
        yield(ByteBuffer.allocate(AUDIO_HEADER + data.size).put(AUDIO).putInt(req.toInt()).putLong(at).put(data).array())
        at += data.size
    }
}

private fun remoteFile(value: Any?): AudioFile {
    val f = value.asObject()
    val trackId = f?.get("track_id") as? String
    val sha256 = f?.get("sha256") as? String
    val size = f?.get("size") as? Long
    val mime = f?.get("mime") as? String
    if (trackId == null || sha256 == null || !SHA256.matches(sha256) ||
        size == null || size !in 1..MAX_FILE || mime !in AudioFolder.SUFFIXES
    ) {
        throw ProtocolError("bad file entry")
    }
    return AudioFile(trackId, "", size, sha256, mime!!)
}

private fun extraRow(e: Extra, hasPicture: Boolean): Map<String, Any?> = listOfNotNull(
    "track_id" to e.trackId,
    e.cover?.takeIf { hasPicture }
        ?.let { "cover" to mapOf("sha256" to it.sha256, "size" to it.size, "mime" to it.mime) },
    e.lyrics?.let { "lyrics" to it },
).toMap()

internal fun remoteExtra(value: Any?): Extra {
    val e = value.asObject()
    val trackId = e?.get("track_id") as? String ?: throw ProtocolError("bad extras entry")
    val lyrics = e["lyrics"]
    if (lyrics != null && lyrics != Lyrics.TIMED && lyrics != Lyrics.PLAIN) throw ProtocolError("bad lyrics entry")
    if (e["cover"] == null) return Extra(trackId, null, lyrics as String?)
    val c = e["cover"].asObject()
    val sha256 = c?.get("sha256") as? String
    val size = c?.get("size") as? Long
    val mime = c?.get("mime") as? String
    if (sha256 == null || !SHA256.matches(sha256) || size == null || size !in 1..CoverFolder.MAX_BYTES ||
        mime !in CoverFolder.SUFFIXES
    ) {
        throw ProtocolError("bad cover entry")
    }
    return Extra(trackId, CoverFile(trackId, "", size, sha256, mime!!), lyrics as String?)
}

private val HIDDEN = setOf(
    CharCategory.CONTROL, CharCategory.FORMAT, CharCategory.SURROGATE, CharCategory.PRIVATE_USE,
    CharCategory.UNASSIGNED, CharCategory.LINE_SEPARATOR, CharCategory.PARAGRAPH_SEPARATOR,
).map { it.value }.toSet()

/** A device's name for showing: no invisible characters, and not too long. */
internal fun displayName(name: String): String {
    val shown = StringBuilder()
    name.codePoints().filter { Character.getType(it) !in HIDDEN }.limit(40).forEach { shown.appendCodePoint(it) }
    return shown.toString().ifBlank { "Unnamed device" }
}
