package tunelink.wear

import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.RemoteException
import com.google.android.gms.common.ConnectionResult
import com.google.android.gms.common.api.internal.ConnectionCallbacks
import com.google.android.gms.common.api.internal.OnConnectionFailedListener
import com.google.android.gms.wearable.WearableListenerService
import com.google.android.gms.wearable.internal.GetConnectedNodesResponse
import com.google.android.gms.wearable.internal.GetLocalNodeResponse
import com.google.android.gms.wearable.internal.IWearableService
import com.google.android.gms.wearable.internal.SendMessageResponse
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.microg.gms.wearable.BaseWearableCallbacks
import org.microg.gms.wearable.WearableClientImpl
import tunelink.watch.Line
import tunelink.watch.Node

/**
 * The connection that Google Play services keep between a watch and its phone, encrypted and only between
 * apps with the same id and key. microG's open library asks them, because Google's own isn't free software.
 */
class PlayLine(private val context: Context) : Line {
    private val connecting = Mutex()
    private var client: Client? = null

    override suspend fun nodes(): List<Node>? = ask { answer ->
        getConnectedNodes(object : BaseWearableCallbacks() {
            override fun onGetConnectedNodesResponse(response: GetConnectedNodesResponse) {
                answer(response.nodes.orEmpty().sortedByDescending { it.isNearby }.map { Node(it.id, it.displayName.orEmpty()) })
            }
        })
    }

    /** The id of this device. Null if Play services don't answer. */
    suspend fun self(): String? = ask { answer ->
        getLocalNode(object : BaseWearableCallbacks() {
            override fun onGetLocalNodeResponse(response: GetLocalNodeResponse) = answer(response.node.id)
        })
    }

    override suspend fun send(node: String, path: String, data: ByteArray): Boolean = ask { answer ->
        sendMessage(object : BaseWearableCallbacks() {
            override fun onSendMessageResponse(response: SendMessageResponse) = answer(response.statusCode == 0)
        }, node, path, data)
    } ?: false

    private suspend fun <T : Any> ask(question: IWearableService.(answer: (T) -> Unit) -> Unit): T? {
        val service = service() ?: return null
        val answer = CompletableDeferred<T>()
        try {
            service.question { answer.complete(it) }
        } catch (_: RemoteException) {
            return null // Play services were just updated or ended: the next question connects again
        }
        return withTimeoutOrNull(ANSWER) { answer.await() }
    }

    private suspend fun service(): IWearableService? = connecting.withLock {
        client?.takeIf { it.isConnected }?.let { return it.serviceInterface }
        val connected = CompletableDeferred<Boolean>()
        val new = Client(
            context.applicationContext,
            object : ConnectionCallbacks {
                override fun onConnected(connectionHint: android.os.Bundle?) { connected.complete(true) }
                override fun onConnectionSuspended(cause: Int) { connected.complete(false) }
            },
            object : OnConnectionFailedListener {
                override fun onConnectionFailed(result: ConnectionResult) { connected.complete(false) }
            },
        )
        // microG goes through its connections on the main thread when Android answers, and crashes the app if
        // another thread adds or removes one at that moment.
        withContext(Dispatchers.Main) {
            client?.end()
            client = new
            new.connect()
        }
        if (withTimeoutOrNull(ANSWER) { connected.await() } == true) new.serviceInterface else null
    }

    private companion object {
        const val ANSWER = 5_000L
    }
}

/**
 * microG also disconnects by itself when Play services refuse, on the thread that brought the answer. Its list of
 * connections is only safe on the main thread, and not while it goes through it there, so its own calls wait their turn.
 */
private class Client(context: Context, callbacks: ConnectionCallbacks, failed: OnConnectionFailedListener) :
    WearableClientImpl(context, null, callbacks, failed) {
    private val main = Handler(Looper.getMainLooper())

    override fun disconnect() {
        main.post { end() }
    }

    /** Disconnects at once. Only for the main thread. */
    fun end() = super.disconnect()
}

/**
 * Receives messages, also while the app is closed. microG's service answers only to the action that Google used
 * until 2016. Today's Play services ask with the action of what arrived, got nothing, and dropped the message.
 */
abstract class MessageService : WearableListenerService() {
    override fun onBind(intent: Intent): IBinder? =
        super.onBind(if (intent.action?.startsWith(OURS) == true) Intent(OURS + "BIND_LISTENER") else intent)

    private companion object {
        const val OURS = "com.google.android.gms.wearable."
    }
}
