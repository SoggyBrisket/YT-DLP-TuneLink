package tunelink.headset

import tunelink.core.Json
import tunelink.core.JsonException

/** A Bluetooth headset as one device sees it. */
data class Headset(
    /** Its Bluetooth address, the same on every device. */
    val id: String,
    val name: String,
    /** Connected to this device, for music. */
    val isOn: Boolean,
)

/** What a device says about the headsets that are paired with it: docs/headset.md. */
data class EarsState(val headsets: List<Headset> = emptyList(), val trouble: Trouble? = null) {
    enum class Trouble {
        /** Android's permission for nearby devices is missing. */
        NOT_ALLOWED,

        /** Bluetooth is off or missing. */
        OFF,

        /** The system doesn't let TuneLink connect headsets. */
        REFUSED,
    }

    fun toFields(): Map<String, Any?> = mapOf(
        "kind" to "state", "trouble" to trouble?.name?.lowercase(),
        "headsets" to headsets.take(MOST).map { mapOf("id" to it.id, "name" to it.name.take(100), "on" to it.isOn) },
    )

    companion object {
        const val MOST = 12

        fun from(f: Map<*, *>) = EarsState(
            (f["headsets"] as? List<*>).orEmpty().take(MOST).mapNotNull { value ->
                val h = value as? Map<*, *> ?: return@mapNotNull null
                val id = (h["id"] as? String)?.uppercase()?.takeIf(ADDRESS::matches) ?: return@mapNotNull null
                Headset(id, (h["name"] as? String).orEmpty().take(100), h["on"] == true)
            },
            Trouble.entries.find { it.name.lowercase() == f["trouble"] },
        )
    }
}

/** A device that the headset can go to. */
data class Spot(val id: String, val name: String, val isOn: Boolean, /** The headset is paired with it. */ val isPaired: Boolean = true)

/** What everyone shows. */
data class HandoffView(
    /** The id of the device that this is sent to. */
    val you: String = PHONE,
    val headset: String? = null,
    val name: String = "",
    val spots: List<Spot> = emptyList(),
    /** Where it is being moved. */
    val moving: String? = null,
    val problem: String? = null,
) {
    fun toFields(): Map<String, Any?> = mapOf(
        "kind" to "view", "you" to you, "headset" to headset, "name" to name, "moving" to moving, "problem" to problem,
        "spots" to spots.map { mapOf("id" to it.id, "name" to it.name, "on" to it.isOn, "paired" to it.isPaired) },
    )

    companion object {
        const val PHONE = "phone"

        fun from(f: Map<*, *>) = HandoffView(
            f["you"] as? String ?: "", f["headset"] as? String, f["name"] as? String ?: "",
            (f["spots"] as? List<*>).orEmpty().mapNotNull { value ->
                (value as? Map<*, *>)?.let { s -> Spot(s["id"] as? String ?: return@mapNotNull null, s["name"] as? String ?: "", s["on"] == true, s["paired"] == true) }
            },
            f["moving"] as? String, f["problem"] as? String,
        )
    }
}

internal val ADDRESS = Regex("[0-9A-F]{2}(:[0-9A-F]{2}){5}")

internal fun Map<String, Any?>.toBytes(): ByteArray = Json.write(this).toByteArray()

internal fun fields(data: ByteArray): Map<*, *>? = try {
    Json.parse(data.toString(Charsets.UTF_8)) as? Map<*, *>
} catch (_: JsonException) {
    null
}

/** The headsets of one device. Android's Bluetooth in the apps, something made up in tests. */
interface Ears {
    val state: kotlinx.coroutines.flow.StateFlow<EarsState>

    /** Looks again, for example after the person allowed it. */
    fun refresh()

    /** Asks the system for it. [state] tells how it went. */
    fun connect(id: String)
    fun disconnect(id: String)
}
