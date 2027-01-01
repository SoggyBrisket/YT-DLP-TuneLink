package tunelink.headset

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import tunelink.watch.Line
import tunelink.watch.Paths

/** The watch's side: says what it has, and does what the phone asks. Shows nothing until the phone says that it is on. */
class WatchEars(private val scope: CoroutineScope, private val line: Line, private val ears: Ears) {
    private val now = MutableStateFlow<HandoffView?>(null)

    /** Null while it is switched off on the phone, or not known. */
    val view: StateFlow<HandoffView?> = now.asStateFlow()
    val state: StateFlow<EarsState> get() = ears.state
    @Volatile private var phone: String? = null

    init {
        scope.launch { ears.state.collect { phone?.let { node -> tell(node) } } }
    }

    /** The app was opened. */
    fun open() {
        now.value = null // it may have been switched off meanwhile
        ears.refresh()
        scope.launch {
            val node = line.nodes()?.firstOrNull()?.id ?: return@launch
            phone = node
            tell(node, isFresh = true)
        }
    }

    fun close() {
        val node = phone ?: return
        scope.launch { line.send(node, Paths.HEADSET, mapOf("kind" to "closed").toBytes()) }
    }

    /** The person allowed it, or not. */
    fun refresh() = ears.refresh()

    fun move(to: String) {
        val headset = now.value?.headset ?: return
        val node = phone ?: return
        scope.launch { line.send(node, Paths.HEADSET, mapOf("kind" to "move", "headset" to headset, "to" to to).toBytes()) }
    }

    fun heard(node: String, data: ByteArray) {
        val f = fields(data) ?: return
        phone = node
        when (f["kind"]) {
            "ask" -> { ears.refresh(); scope.launch { tell(node) } }
            "do" -> (f["headset"] as? String)?.let { if (f["on"] == true) ears.connect(it) else ears.disconnect(it) }
            "off" -> now.value = null
            "view" -> now.value = HandoffView.from(f)
        }
    }

    private val telling = Mutex()

    /** One after the other, so that the last word is the newest. */
    private suspend fun tell(node: String, isFresh: Boolean = false) = telling.withLock {
        val fields = ears.state.value.toFields()
        line.send(node, Paths.HEADSET, (if (isFresh) fields + ("show" to true) else fields).toBytes())
    }
}
