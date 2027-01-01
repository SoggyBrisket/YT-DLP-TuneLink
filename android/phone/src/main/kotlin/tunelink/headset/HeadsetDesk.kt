package tunelink.headset

import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.Settings
import tunelink.core.Peer
import tunelink.devices.Devices
import tunelink.watch.Line
import tunelink.watch.Paths

/**
 * Moves a Bluetooth headset between this phone, its watch and the PCs that are linked to it. A headset usually
 * stays with the device that has it, so that one has to let go before another can take it. The phone knows all of
 * them, so it leads: docs/headset.md.
 *
 * Off until the person switches it on. Then nothing is asked and nobody is answered.
 */
class HeadsetDesk(
    private val scope: CoroutineScope,
    private val settings: Settings,
    private val ears: Ears,
    private val devices: Devices,
    private val line: Line,
    private val patience: Patience = Patience(),
) {
    /** In milliseconds. */
    class Patience(
        val letGo: Long = 8_000, val take: Long = 9_000, val answer: Long = 3_000,
        /** A headset isn't ready for the next device the moment it is free. */
        val rest: Long = 1_200,
    )

    /** One of the other devices. [peer] is null for a watch. */
    private data class Place(
        val id: String, val name: String, val peer: Peer?, val state: EarsState,
        /** Which message this was. */
        val heard: Long,
        /** Somebody looks at it. A watch is only told what it shows, to leave it asleep. */
        val isOpen: Boolean,
    )

    private val places = MutableStateFlow<Map<String, Place>>(emptyMap())
    private val moving = MutableStateFlow<Pair<String, String>?>(null) // headset and device
    private val problem = MutableStateFlow<String?>(null)
    private val now = MutableStateFlow(HandoffView())
    private val messages = AtomicLong()
    private val changed = Channel<Unit>(Channel.CONFLATED)

    /** What came in, one after the other, or an old word could count as the last one. */
    private val inbox = Channel<suspend () -> Unit>(Channel.UNLIMITED)

    /** Devices that know nothing yet, or forgot it. */
    private val wantsView = ConcurrentHashMap.newKeySet<String>()

    /** With `you` as this phone. */
    val view: StateFlow<HandoffView> = now.asStateFlow()
    val trouble: StateFlow<EarsState> get() = ears.state

    /** All headsets that any of the devices knows. */
    fun headsets(): List<Headset> = (listOf(ears.state.value) + places.value.values.map { it.state })
        .flatMap { it.headsets }.groupBy { it.id }.map { (id, all) -> Headset(id, all.firstOrNull { it.name.isNotEmpty() }?.name ?: id, all.any { it.isOn }) }

    fun start() {
        devices.onPlugin = ::heardPc
        scope.launch { for (message in inbox) message() }
        scope.launch {
            settings.headset.state.collect { on ->
                if (on) {
                    ears.refresh()
                    askAll()
                } else {
                    for (place in places.value.values) say(place, mapOf("kind" to "off"))
                    places.value = emptyMap()
                    problem.value = null
                }
            }
        }
        scope.launch { // one that is out of reach can't hold up the others, and one that is back is asked
            devices.view.map { all -> all.filter { it.isConnected }.map { it.peer } }.distinctUntilChanged().collect { here ->
                places.update { old -> old.filterValues { p -> p.peer == null || here.any { it.deviceId == p.id } } }
                if (settings.headset.state.value) for (peer in here) tell(peer, mapOf("kind" to "ask"))
            }
        }
        scope.launch {
            combine(ears.state, places, moving, problem, settings.headsetChosen.state) { _, _, _, _, _ -> }.collect { changed.trySend(Unit) }
        }
        scope.launch { // one sender, or an old view could arrive after a newer one
            val told = HashMap<String, HandoffView>()
            for (x in changed) {
                val view = look()
                now.value = view
                if (!settings.headset.state.value) { told.clear(); continue }
                for (place in places.value.values) {
                    if (wantsView.remove(place.id)) told -= place.id
                    if (!place.isOpen || told[place.id] == view) continue
                    told[place.id] = view
                    say(place, view.copy(you = place.id).toFields())
                }
            }
        }
    }

    private fun look(): HandoffView {
        val all = headsets()
        val chosen = moving.value?.first ?: settings.headsetChosen.state.value
        val headset = all.find { it.id == chosen } ?: all.find { it.isOn } ?: all.firstOrNull()
        fun spot(id: String, name: String, state: EarsState): Spot {
            val seen = state.headsets.find { it.id == headset?.id }
            return Spot(id, name, seen?.isOn == true, seen != null)
        }
        val spots = listOf(spot(HandoffView.PHONE, "Phone", ears.state.value)) +
            places.value.values.sortedBy { it.name }.map { spot(it.id, it.name, it.state) }
        return HandoffView(HandoffView.PHONE, headset?.id, headset?.name.orEmpty(), spots, moving.value?.second, problem.value)
    }

    private suspend fun say(place: Place, fields: Map<String, Any?>) {
        if (place.peer != null) tell(place.peer, fields) else line.send(place.id, Paths.HEADSET, fields.toBytes())
    }

    private fun tell(peer: Peer, fields: Map<String, Any?>) = devices.sendPlugin(peer, PLUGIN, fields)

    /** Asks every device that can be reached what it has. */
    fun askAll() {
        if (!settings.headset.state.value) return
        for (peer in devices.connected()) tell(peer, mapOf("kind" to "ask"))
        scope.launch { for (node in line.nodes().orEmpty()) line.send(node.id, Paths.HEADSET, mapOf("kind" to "ask").toBytes()) }
    }

    private fun heardPc(peer: Peer, plugin: String, data: Map<String, Any?>) {
        if (plugin == PLUGIN) inbox.trySend { heard(peer.deviceId, peer.name, peer, data) }
    }

    /** From a watch. */
    fun heardWatch(node: String, data: ByteArray) {
        val f = fields(data) ?: return
        if (!settings.headset.state.value) return // and ask for nothing
        inbox.trySend { heard(node, line.nodes()?.find { it.id == node }?.name?.ifEmpty { null } ?: "Watch", null, f) }
    }

    private fun heard(id: String, name: String, peer: Peer?, f: Map<*, *>) {
        if (!settings.headset.state.value) return
        when (f["kind"]) {
            "state" -> {
                val before = places.value[id]
                val place = Place(id, name, peer, EarsState.from(f), messages.incrementAndGet(), peer != null || f["show"] == true || before?.isOpen == true)
                if (before == null || f["show"] == true) wantsView += id
                places.update { it + (id to place) }
            }
            "move" -> move(f["headset"] as? String ?: return, f["to"] as? String ?: return)
            "closed" -> places.update { all -> all[id]?.let { all + (id to it.copy(isOpen = false)) } ?: all }
            "gone" -> places.update { it - id }
        }
    }

    /** The person wants the headset there. Does nothing while another move runs. */
    @Synchronized
    fun move(headset: String, to: String): Job? {
        if (moving.value != null || !settings.headset.state.value) return null
        problem.value = null
        moving.value = headset to to
        return scope.launch {
            settings.headsetChosen.set(headset)
            try {
                problem.value = hand(headset, to)
            } finally {
                moving.value = null
            }
        }
    }

    private fun stateOf(id: String) = if (id == HandoffView.PHONE) ears.state.value else places.value[id]?.state
    private fun nameOf(id: String) = if (id == HandoffView.PHONE) "the phone" else places.value[id]?.name ?: "that device"
    private fun isOn(headset: String, id: String) = stateOf(id)?.headsets.orEmpty().any { it.id == headset && it.isOn }

    private suspend fun order(headset: String, id: String, on: Boolean) {
        if (id == HandoffView.PHONE) return if (on) ears.connect(headset) else ears.disconnect(headset)
        places.value[id]?.let { say(it, mapOf("kind" to "do", "headset" to headset, "on" to on)) }
    }

    /** True once it is as wanted there. */
    private suspend fun waitFor(headset: String, id: String, on: Boolean, millis: Long): Boolean = withTimeoutOrNull(millis) {
        combine(ears.state, places) { _, _ -> isOn(headset, id) }.first { it == on }
    } != null

    /** What went wrong, for the person, or null. */
    private suspend fun hand(headset: String, to: String): String? {
        askAgain()
        val target = stateOf(to) ?: return "That device can't be reached now."
        if (isOn(headset, to)) return null
        if (target.trouble != EarsState.Trouble.REFUSED) trouble(target, to)?.let { return it } // an update may have changed that
        if (target.headsets.none { it.id == headset }) return "Pair the headset with ${nameOf(to)} once, in its Bluetooth settings. After that it can be moved there."
        val from = (listOf(HandoffView.PHONE) + places.value.keys).filter { it != to && isOn(headset, it) }
        for (id in from) {
            order(headset, id, on = false)
            if (!waitFor(headset, id, on = false, patience.letGo)) return "The headset didn't let go of ${nameOf(id)}."
        }
        if (from.isNotEmpty()) delay(patience.rest)
        repeat(TRIES) {
            order(headset, to, on = true)
            if (waitFor(headset, to, on = true, patience.take)) return null
            stateOf(to)?.let { s -> if (s.trouble != null) return giveBack(headset, from) + trouble(s, to) }
            delay(patience.rest)
        }
        return giveBack(headset, from) + "${nameOf(to).replaceFirstChar { it.uppercase() }} couldn't connect to the headset. Is it switched on and close by?"
    }

    private suspend fun giveBack(headset: String, from: List<String>): String {
        val first = from.firstOrNull() ?: return ""
        order(headset, first, on = true)
        return if (waitFor(headset, first, on = true, patience.take)) "It is back on ${nameOf(first)}. " else ""
    }

    private fun trouble(state: EarsState, id: String) = when (state.trouble) {
        null -> null
        EarsState.Trouble.OFF -> "Bluetooth is off on ${nameOf(id)}."
        EarsState.Trouble.NOT_ALLOWED -> "TuneLink may not use Bluetooth on ${nameOf(id)}. Open TuneLink there and allow Nearby devices."
        EarsState.Trouble.REFUSED -> "The system on ${nameOf(id)} doesn't let TuneLink connect headsets. Choose it in the Bluetooth settings there."
    }

    /**
     * What they said before can be old: TuneLink on a watch only runs when it is spoken to, and the plugin on a PC may
     * have been switched off. One that doesn't answer now can't take part.
     */
    private suspend fun askAgain() {
        val before = messages.get()
        val nodes = line.nodes().orEmpty().map { it.id }
        for (place in places.value.values) if (place.peer != null || place.id in nodes) say(place, mapOf("kind" to "ask"))
        fun isFresh(place: Place) = place.heard > before
        withTimeoutOrNull(patience.answer) { places.first { all -> all.values.all(::isFresh) } }
        places.update { all -> all.filterValues(::isFresh) }
    }

    companion object {
        /** The id of the plugin on the PC. */
        const val PLUGIN = "headset"
        private const val TRIES = 2
    }
}
