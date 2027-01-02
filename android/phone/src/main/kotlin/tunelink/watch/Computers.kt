package tunelink.watch

import tunelink.core.Peer
import tunelink.core.Track
import tunelink.devices.Devices

/**
 * What the PCs that are linked to this phone play, for as long as a watch is open. A PC only answers: it is
 * asked every few seconds, says at once when something changes, and stops when it isn't asked any more.
 */
internal class Computers(
    private val devices: Devices,
    private val clock: () -> Long,
    /** One of them said something new. */
    private val onNews: () -> Unit,
) {
    class Pc(
        val peer: Peer, val now: Now,
        /** The song or episode, to find its picture. */
        val track: Track?,
        val heardAt: Long,
        /** When it began to play, by this phone's clock. Null if it hasn't yet. */
        val startedAt: Long?,
    ) {
        val id: String get() = peer.deviceId
        val player get() = Player(id, peer.name)
    }

    private class Asked(val peer: Peer) {
        var at: Long? = null

        /** Since when an answer is due. */
        var openSince: Long? = null
    }

    /** By device id, like [asked]. Both are guarded by [asked]. */
    private val pcs = HashMap<String, Pc>()
    private val asked = HashMap<String, Asked>()

    init {
        devices.onRemote = ::heard
    }

    /** Those that answered since the watch was opened. Older versions of the PC app never do. */
    fun all(): List<Pc> = synchronized(asked) { pcs.values.toList() }

    /** A connected device was asked and hasn't said a first word yet. Older PC apps and other phones never do. */
    fun isAwaited(): Boolean = devices.connected().let { here -> synchronized(asked) { here.any { it.deviceId !in pcs } } }

    /** It isn't connected any more, or doesn't answer. */
    fun isGone(pc: Pc): Boolean {
        if (devices.connected().none { it.isSame(pc.peer) }) return true
        val since = synchronized(asked) { asked[pc.id]?.openSince } ?: return false
        return clock() - since > PATIENCE
    }

    /** Call it often. It asks each PC when its turn has come. */
    fun ask() {
        val time = clock()
        val here = devices.connected()
        val due = synchronized(asked) {
            // One that comes back is asked at once.
            asked.values.filter { a -> here.none { it.isSame(a.peer) } }.forEach { it.at = null; it.openSince = null }
            here.filter { peer ->
                val a = asked[peer.deviceId]?.takeIf { it.peer.isSame(peer) } ?: Asked(peer).also { asked[peer.deviceId] = it }
                (a.at.let { it == null || time - it >= EVERY }).also { if (it) a.isAsked(time) }
            }
        }
        for (peer in due) devices.sendRemote(peer, "on")
    }

    /** The watch was closed. */
    fun leave() {
        val told = synchronized(asked) {
            asked.values.map { it.peer }.also { asked.clear(); pcs.clear() }
        }
        for (peer in told) devices.sendRemote(peer, "off")
    }

    fun press(pc: Pc, press: Press) {
        synchronized(asked) { asked[pc.id]?.isAsked(clock()) } // it answers to this too
        devices.sendRemote(pc.peer, "do", "act" to press.act.name.lowercase(), "song" to press.songId, "value" to press.value)
    }

    private fun Asked.isAsked(time: Long) {
        at = time
        if (openSince == null) openSince = time
    }

    private fun heard(peer: Peer, message: Map<String, Any?>) {
        val now = Now.from(message)?.takeIf { (it.song?.id?.length ?: 0) <= MAX_ID } ?: return
        val time = clock()
        val picture = (message["song"] as? Map<*, *>)?.get("picture") as? String
        val track = now.song?.let { Track(it.id, it.title, thumbnailUrl = picture) }
        val started = (message["ago"] as? Long)?.takeIf { it >= 0 }?.let { time - it }
        synchronized(asked) {
            val a = asked[peer.deviceId]?.takeIf { it.peer.isSame(peer) } ?: return // too late
            a.openSince = null
            pcs[peer.deviceId] = Pc(a.peer, now.copy(player = null, others = emptyList(), isGone = false), track, time, started)
        }
        onNews()
    }

    /** A link names the PC as it does today, and the store as it did when they were paired. */
    private fun Peer.isSame(other: Peer) = publicKey.contentEquals(other.publicKey)

    private companion object {
        const val EVERY = 5_000L
        const val PATIENCE = 4_000L
        const val MAX_ID = 200
    }
}
