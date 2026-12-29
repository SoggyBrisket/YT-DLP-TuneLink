package tunelink.wear

import android.content.Context
import android.os.RemoteException
import com.google.android.gms.common.ConnectionResult
import com.google.android.gms.common.api.internal.ConnectionCallbacks
import com.google.android.gms.common.api.internal.OnConnectionFailedListener
import com.google.android.gms.wearable.internal.GetConnectedNodesResponse
import com.google.android.gms.wearable.internal.GetLocalNodeResponse
import com.google.android.gms.wearable.internal.IWearableService
import com.google.android.gms.wearable.internal.SendMessageResponse
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import org.microg.gms.wearable.BaseWearableCallbacks
import org.microg.gms.wearable.WearableClientImpl
import tunelink.watch.Line

/**
 * The connection that Google Play services keep between a watch and its phone, encrypted and only between
 * apps with the same id and key. microG's open library asks them, because Google's own isn't free software.
 */
class PlayLine(private val context: Context) : Line {
    private val connecting = Mutex()
    private var client: WearableClientImpl? = null

    override suspend fun nodes(): List<String> = ask { answer ->
        getConnectedNodes(object : BaseWearableCallbacks() {
            override fun onGetConnectedNodesResponse(response: GetConnectedNodesResponse) {
                answer(response.nodes.orEmpty().sortedByDescending { it.isNearby }.map { it.id })
            }
        })
    } ?: emptyList()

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
        client?.disconnect()
        val connected = CompletableDeferred<Boolean>()
        val new = WearableClientImpl(
            context.applicationContext, null,
            object : ConnectionCallbacks {
                override fun onConnected(connectionHint: android.os.Bundle?) { connected.complete(true) }
                override fun onConnectionSuspended(cause: Int) { connected.complete(false) }
            },
            object : OnConnectionFailedListener {
                override fun onConnectionFailed(result: ConnectionResult) { connected.complete(false) }
            },
        )
        client = new
        new.connect()
        if (withTimeoutOrNull(ANSWER) { connected.await() } == true) new.serviceInterface else null
    }

    private companion object {
        const val ANSWER = 5_000L
    }
}
