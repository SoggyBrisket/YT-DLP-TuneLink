package tunelink.phone

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import java.io.IOException
import java.util.UUID
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import tunelink.devices.Dialer
import tunelink.devices.Nearby
import tunelink.devices.Radio
import tunelink.link.ByteStream

/** Bluetooth Classic to the PC's service, as docs/protocol.md describes it. */
@SuppressLint("MissingPermission") // asked for before `radio` becomes READY
class BluetoothDialer(private val context: Context) : Dialer {
    private val adapter: BluetoothAdapter? = context.getSystemService(BluetoothManager::class.java)?.adapter
    private val now = MutableStateFlow(look())
    override val radio: StateFlow<Radio> = now.asStateFlow()

    init {
        val changes = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) = refresh()
        }
        context.registerReceiver(changes, IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED))
    }

    /** Call it after the person answered the permission question. */
    fun refresh() {
        now.value = look()
    }

    private fun look(): Radio = when {
        adapter == null -> Radio.MISSING
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            context.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED ->
            Radio.NOT_ALLOWED
        !adapter.isEnabled -> Radio.OFF
        else -> Radio.READY
    }

    /** The first time, Android also asks the person to pair the two over Bluetooth. */
    override fun dial(address: String): ByteStream {
        val device = try {
            adapter?.getRemoteDevice(address)
        } catch (_: IllegalArgumentException) {
            null
        } ?: throw IOException("no such Bluetooth device")
        val socket = device.createRfcommSocketToServiceRecord(SERVICE)
        try {
            socket.connect()
        } catch (e: IOException) {
            socket.close()
            throw e
        }
        return ByteStream(socket.inputStream, socket.outputStream, socket::close)
    }

    override fun known(): List<Nearby> =
        if (radio.value != Radio.READY) emptyList()
        else adapter?.bondedDevices.orEmpty().map { Nearby(it.name ?: it.address, it.address) }.sortedBy { it.name }

    private companion object {
        val SERVICE: UUID = UUID.fromString("7b0f4c52-6d1e-4f0a-9c55-2f1f3a8e6d10")
    }
}
