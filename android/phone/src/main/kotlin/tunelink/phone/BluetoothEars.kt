package tunelink.phone

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothA2dp
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothClass
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import java.lang.reflect.InvocationTargetException
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import tunelink.headset.Ears
import tunelink.headset.EarsState
import tunelink.headset.EarsState.Trouble
import tunelink.headset.Headset

/**
 * The headsets that are paired with this phone or watch. Android's public interface can show them but not connect
 * them. The methods for that exist and ask for no more than the permission for nearby devices, but aren't
 * documented for apps, so they are called by name and may be refused one day: then [EarsState.trouble] says so.
 */
@SuppressLint("MissingPermission") // look() checks it before anything else
class BluetoothEars(private val context: Context) : Ears {
    private val adapter: BluetoothAdapter? = context.getSystemService(BluetoothManager::class.java)?.adapter
    private val proxies = ConcurrentHashMap<Int, BluetoothProfile>()
    private val now = MutableStateFlow(EarsState())
    @Volatile private var isRefused = false
    private var isListening = false
    override val state: StateFlow<EarsState> = now.asStateFlow()

    /** Android's services for headsets are there. Before that, nothing can be connected. */
    val isReady: Boolean get() = proxies.size == 2

    @Synchronized
    override fun refresh() {
        if (!isListening && isAllowed() && adapter != null) listen(adapter)
        now.value = look()
    }

    private fun listen(adapter: BluetoothAdapter) {
        isListening = true
        val changes = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) = refresh()
        }
        val filter = IntentFilter(BluetoothA2dp.ACTION_CONNECTION_STATE_CHANGED)
        filter.addAction(BluetoothAdapter.ACTION_STATE_CHANGED)
        filter.addAction(BluetoothDevice.ACTION_BOND_STATE_CHANGED)
        context.registerReceiver(changes, filter) // only the system can send these
        val services = object : BluetoothProfile.ServiceListener {
            override fun onServiceConnected(profile: Int, proxy: BluetoothProfile) {
                proxies[profile] = proxy
                refresh()
            }

            override fun onServiceDisconnected(profile: Int) {
                proxies.remove(profile)
                refresh()
            }
        }
        for (profile in listOf(BluetoothProfile.A2DP, BluetoothProfile.HEADSET)) adapter.getProfileProxy(context, services, profile)
    }

    private fun isAllowed() = Build.VERSION.SDK_INT < Build.VERSION_CODES.S ||
        context.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED

    private fun look(): EarsState = try {
        when {
            !isAllowed() -> EarsState(trouble = Trouble.NOT_ALLOWED)
            adapter?.isEnabled != true -> EarsState(trouble = Trouble.OFF)
            else -> {
                val music = proxies[BluetoothProfile.A2DP]
                val found = adapter.bondedDevices.orEmpty().filter { it.bluetoothClass?.majorDeviceClass == BluetoothClass.Device.Major.AUDIO_VIDEO }
                EarsState(
                    found.map { Headset(it.address, it.name.orEmpty(), music?.getConnectionState(it) == BluetoothProfile.STATE_CONNECTED) }.sortedBy { it.name },
                    if (isRefused) Trouble.REFUSED else null,
                )
            }
        }
    } catch (_: SecurityException) { // taken away meanwhile
        EarsState(trouble = Trouble.NOT_ALLOWED)
    }

    /** Android connects the part for calls by itself a few seconds after the one for music. */
    override fun connect(id: String) {
        isRefused = !call(BluetoothProfile.A2DP, "connect", id)
        refresh()
    }

    override fun disconnect(id: String) {
        call(BluetoothProfile.HEADSET, "disconnect", id) // first, or the headset would stay with this device for calls
        isRefused = !call(BluetoothProfile.A2DP, "disconnect", id)
        refresh()
    }

    /** False if the system doesn't let apps do that. Whether it works shows later. */
    private fun call(profile: Int, name: String, id: String): Boolean {
        val proxy = proxies[profile] ?: return true
        return try {
            proxy.javaClass.getMethod(name, BluetoothDevice::class.java).invoke(proxy, adapter?.getRemoteDevice(id))
            true
        } catch (e: InvocationTargetException) {
            if (e.cause !is SecurityException) throw e
            false
        } catch (_: NoSuchMethodException) {
            false
        } catch (_: IllegalArgumentException) { // no address
            true
        }
    }
}
