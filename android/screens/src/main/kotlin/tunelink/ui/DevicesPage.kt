package tunelink.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import java.io.IOException
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import tunelink.App
import tunelink.core.Peer
import tunelink.core.Removals
import tunelink.core.Score
import tunelink.devices.DeviceView
import tunelink.devices.Radio
import tunelink.devices.Status
import tunelink.headset.EarsState
import tunelink.headset.HeadsetDesk
import tunelink.link.HandshakeFailed
import tunelink.link.InvalidPairingCode
import tunelink.link.PairingCode
import tunelink.update.Step
import tunelink.update.isNewer
import tunelink.watch.WatchDesk
import tunelink.watch.WatchInstall
import tunelink.watch.WatchVersion
import tunelink.watch.WatchView

@Composable
fun Panel(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier.fillMaxWidth().padding(horizontal = room.margin, vertical = 6.dp).clip(Corners.panel)
            .background(look.surface).padding(16.dp),
        Arrangement.spacedBy(10.dp), content = content,
    )
}

@Composable
fun DevicesPage(app: App, nav: Nav) {
    val devices by app.devices.view.collectAsState()
    val radio by app.devices.radio.collectAsState()
    val wifi by app.devices.usesWifi.collectAsState()
    val allow = LocalPlatform.current.rememberPermission(Permission.BLUETOOTH) {}
    var leaving by remember { mutableStateOf<Peer?>(null) }
    LaunchedEffect(Unit) { app.devices.connectNow() }
    LazyColumn {
        item {
            Text(
                "Devices", Modifier.padding(start = room.margin, top = 16.dp, bottom = 12.dp),
                style = MaterialTheme.typography.headlineMedium, color = look.text,
            )
        }
        // A PC that is connected over Wi-Fi shows that nothing is missing.
        if (devices.none { it.isConnected }) item { RadioHint(radio, wifi, allow) }
        items(devices, { it.peer.deviceId }) { d -> DevicePanel(app, d, radio) { leaving = d.peer } }
        if (devices.isEmpty()) {
            item {
                Message("Connect your PC", "Open Devices in TuneLink on the PC and choose to add a phone. Then scan the code it shows.")
            }
        }
        item {
            Box(Modifier.fillMaxWidth().padding(16.dp), Alignment.Center) {
                val text = if (devices.isEmpty()) "Scan the code" else "Add another PC"
                val scan = { nav.open(Route.Scan) }
                val canScan = radio == Radio.READY || wifi
                if (devices.isEmpty()) MainButton(text, Icons.Scan, canScan, scan)
                else SideButton(text, Icons.Scan, canScan, scan)
            }
        }
        item { app.headset?.let { HeadsetPanel(app, it, allow) } }
        item { app.watch?.let { WatchPanel(app, it) } }
    }
    leaving?.let { peer ->
        AlertDialog(
            onDismissRequest = { leaving = null }, containerColor = look.surface,
            title = { Text("Forget ${peer.name}?") },
            text = { Text("They stop syncing. Your songs and playlists stay on both.") },
            confirmButton = {
                TextButton({
                    leaving = null
                    app.scope.launch { app.devices.unpair(peer) }
                }) { Text("Forget") }
            },
            dismissButton = { TextButton({ leaving = null }) { Text("Cancel") } },
        )
    }
    devices.firstOrNull { it.question != null }?.let { Question(app, it.peer, it.question!!) }
}

@Composable
private fun RadioHint(radio: Radio, wifi: Boolean, allow: () -> Unit) {
    val platform = LocalPlatform.current
    when (radio) {
        Radio.READY -> Unit
        Radio.MISSING -> Panel {
            Text(
                if (wifi) "This phone has no Bluetooth. It connects to a PC over Wi-Fi."
                else "This phone has no Bluetooth. To connect to a PC, switch on “Use Wi-Fi too” in Settings, under Devices.",
                color = look.text,
            )
        }
        Radio.OFF -> Panel {
            Text("Bluetooth is off.", color = look.text, style = MaterialTheme.typography.bodyLarge)
            if (wifi) Text("A PC without Bluetooth connects over Wi-Fi, and doesn't need it.", color = look.muted, style = MaterialTheme.typography.bodyMedium)
            MainButton("Switch it on", null) { platform.switchBluetoothOn() }
        }
        Radio.NOT_ALLOWED -> Panel {
            Text("Allow Nearby devices", color = look.text, style = MaterialTheme.typography.bodyLarge)
            Text(
                "TuneLink connects to your PC over Bluetooth. Android calls that permission Nearby devices." +
                    if (wifi) " A PC without Bluetooth connects over Wi-Fi, and doesn't need it." else "",
                color = look.muted, style = MaterialTheme.typography.bodyMedium,
            )
            MainButton("Allow", null, onClick = allow)
        }
    }
}

@Composable
private fun DevicePanel(app: App, d: DeviceView, radio: Radio, onForget: () -> Unit) {
    val library by app.library.view.collectAsState()
    val missing = d.files.keys.count { it in library.trackIds && it !in library.here && library.score(it) > Score.LOWEST }
    Panel {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Devices, null, tint = if (d.isConnected) look.accent else look.muted)
            Column(Modifier.weight(1f).padding(horizontal = 14.dp)) {
                Text(d.peer.name, style = MaterialTheme.typography.bodyLarge, color = look.text)
                Text(statusText(d, radio), style = MaterialTheme.typography.bodySmall, color = look.muted)
            }
            Menu("More for ${d.peer.name}", listOf(Action("Forget this PC", Icons.Delete, onForget)))
        }
        d.problem?.let { Text(it, style = MaterialTheme.typography.bodyMedium, color = look.text) }
        val copying = d.copying
        if (copying != null) {
            Text("Copying song ${copying.song} of ${copying.songs}", style = MaterialTheme.typography.bodyMedium, color = look.text)
            LinearProgressIndicator(
                progress = if (copying.size > 0) copying.done.toFloat() / copying.size else 0f, Modifier.fillMaxWidth(),
            )
        }
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            if (copying != null) {
                PanelButton("Stop") { app.devices.stopCopying(d.peer) }
            } else if (d.isConnected && missing > 0) {
                MainButton("Copy ${songsText(missing)} here", Icons.Download) { app.devices.copy(d.peer) }
            }
            if (d.isConnected && copying == null) PanelButton("Sync", Icons.Refresh, !d.isSyncing) { app.devices.syncNow() }
            if (d.status == Status.AWAY && (radio == Radio.READY || d.hasNetwork)) PanelButton("Connect", Icons.Refresh) { app.devices.connectNow() }
        }
    }
}

/** Hands a headset from one device to another. Off until the person switches it on. */
@Composable
private fun HeadsetPanel(app: App, desk: HeadsetDesk, allow: () -> Unit) {
    val isOn by app.settings.headset.state.collectAsState()
    val view by desk.view.collectAsState()
    val mine by desk.trouble.collectAsState()
    LaunchedEffect(isOn) { desk.askAll() }
    val small = MaterialTheme.typography.bodyMedium
    Panel {
        Toggle("Hand over a headset", "Moves a Bluetooth headset between this phone, your watch and your PCs with one press.", isOn) {
            app.settings.headset.set(it)
            if (it) allow()
        }
        if (!isOn) return@Panel
        if (mine.trouble == EarsState.Trouble.NOT_ALLOWED) {
            Text("Android calls the permission for this Nearby devices.", style = small, color = look.muted)
            return@Panel PanelButton("Allow", onClick = allow)
        }
        if (view.headset == null) {
            return@Panel Text("No headset yet. Pair it with this phone in Android's Bluetooth settings.", style = small, color = look.text)
        }
        val all = desk.headsets()
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Headset, null, tint = if (view.spots.any { it.isOn }) look.accent else look.muted)
            Text(view.name, Modifier.weight(1f).padding(horizontal = 14.dp), style = MaterialTheme.typography.bodyLarge, color = look.text)
            if (all.size > 1) Menu("Another headset", all.map { h -> Action(h.name, Icons.Headset) { app.settings.headsetChosen.set(h.id) } })
        }
        for (spot in view.spots) Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            val about = when {
                spot.id == view.moving -> "On its way"
                spot.isOn -> "The headset is here"
                !spot.isPaired -> "Pair the headset with it once, in its Bluetooth settings"
                else -> "Ready"
            }
            Column(Modifier.weight(1f)) {
                Text(if (spot.id == view.you) "This phone" else spot.name, style = MaterialTheme.typography.bodyLarge, color = look.text)
                Text(about, style = MaterialTheme.typography.bodySmall, color = if (spot.isOn) look.accent else look.muted)
            }
            if (!spot.isOn && spot.isPaired) PanelButton("Move here", isEnabled = view.moving == null) { desk.move(view.headset!!, spot.id) }
        }
        view.problem?.let { Text(it, style = small, color = look.text) }
        if (view.spots.size == 1) {
            Text("For a PC, switch on the Headset plugin in TuneLink there. For the watch, open TuneLink on it.", style = small, color = look.muted)
        }
    }
}

/** Only on a phone that is set up for watches. */
@Composable
private fun WatchPanel(app: App, desk: WatchDesk) {
    var watches by remember { mutableStateOf<List<WatchView>?>(null) }
    LaunchedEffect(desk) {
        while (true) {
            watches = desk.look()
            delay(2_000)
        }
    }
    val all = watches ?: return
    val found = app.updates?.view?.collectAsState()?.value?.found?.version
    val mine = LocalPlatform.current.version
    for (w in all.ifEmpty { listOf(null) }) Panel {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Devices, null, tint = if (w?.state == WatchView.State.OPEN) look.accent else look.muted)
            Column(Modifier.weight(1f).padding(horizontal = 14.dp)) {
                Text(w?.name?.ifEmpty { null } ?: "Watch", style = MaterialTheme.typography.bodyLarge, color = look.text)
                Text(watchText(w), style = MaterialTheme.typography.bodySmall, color = look.muted)
            }
        }
        val on = w?.version
        val newer = on?.let { listOfNotNull(it.newer, found, mine).filter { v -> isNewer(v, it.version) } }.orEmpty()
            .reduceOrNull { a, b -> if (isNewer(b, a)) b else a }
        on?.let { WatchUpdate(it, newer) { desk.update(w.id) } }
        val install = app.watchInstall
        // Also after the person looked at another page meanwhile.
        var isOpen by remember { mutableStateOf(install != null && install.view.value != WatchInstall.View()) }
        if (install != null) {
            if (isOpen) {
                WatchSteps(install) { install.reset(); isOpen = false }
            } else if (newer != null) {
                TextButton({ isOpen = true }) { Text("Install it from this phone instead") }
            }
        }
    }
}

/** The watch app's version, and the button that has the watch fetch a newer one. */
@Composable
private fun WatchUpdate(on: WatchVersion, newer: String?, onUpdate: () -> Unit) {
    val text = when {
        on.step == Step.CHECKING -> "The watch is asking GitHub"
        on.step == Step.DOWNLOADING && on.bytes == 0L -> "The watch is looking for Wi-Fi, which is quicker than Bluetooth"
        on.step == Step.DOWNLOADING -> "The watch is downloading, ${sizeText(on.bytes)} of ${sizeText(on.total)}"
        on.step == Step.INSTALLING -> "Installing on the watch. If it takes longer than a minute, open TuneLink there: Android may have a question."
        on.problem != null -> "On the watch: ${on.problem}"
        newer != null -> "The watch has TuneLink ${on.version}, and $newer is out."
        else -> "The watch has TuneLink ${on.version}."
    }
    Text(text, style = MaterialTheme.typography.bodySmall, color = look.muted)
    if (on.step == Step.DOWNLOADING && on.total > 0) {
        LinearProgressIndicator(on.bytes.toFloat() / on.total, Modifier.fillMaxWidth(), look.accent, look.raised)
    }
    if (on.step == Step.NONE && newer != null) MainButton("Update the watch", null, onClick = onUpdate)
}

private val STEPS = listOf(
    "Connect the watch to the same Wi-Fi as this phone, and switch a VPN on the phone off.",
    "On the watch, open Settings > System > About > Versions and press Build number seven times.",
    "Go to Settings > Developer options and turn on ADB debugging and Wireless debugging.",
    "Open Wireless debugging, press Pair new device and leave that page open.",
)

/** The way past a TuneLink on the watch that can't update itself. */
@Composable
private fun WatchSteps(install: WatchInstall, onClose: () -> Unit) {
    val now by install.view.collectAsState()
    var code by remember { mutableStateOf("") }
    var address by remember { mutableStateOf("") }
    val small = MaterialTheme.typography.bodyMedium
    if (now.step == WatchInstall.Step.CODE) {
        STEPS.forEachIndexed { i, text -> Text("${i + 1}.  $text", style = small, color = look.text) }
    }
    val text = when (now.step) {
        WatchInstall.Step.CODE -> "5.  Type in what the watch shows. The phone switches wireless debugging off again when it is done."
        WatchInstall.Step.DOWNLOADING -> "Getting the newest TuneLink for the watch"
        WatchInstall.Step.PAIRING -> "Pairing with the watch"
        WatchInstall.Step.FINDING -> "Paired. Looking for the watch"
        WatchInstall.Step.PORT -> "Paired. On the watch, go back one page, to Wireless debugging. It shows the address with another port. Type that port in:"
        WatchInstall.Step.INSTALLING -> "Installing on the watch. This takes a minute."
        WatchInstall.Step.DONE -> "The newest TuneLink is on your watch, and wireless debugging is off again."
    }
    Text(text, style = small, color = look.text)
    if (now.isBusy) LinearProgressIndicator(Modifier.fillMaxWidth(), look.accent, look.raised)
    now.problem?.let { Text(it, style = small, color = look.accent) }
    val numbers = KeyboardOptions(keyboardType = KeyboardType.Number)
    if (now.step == WatchInstall.Step.CODE) {
        OutlinedTextField(code, { code = it.take(8) }, singleLine = true, label = { Text("Pairing code") }, keyboardOptions = numbers)
        if (now.asksAddress) {
            OutlinedTextField(address, { address = it.take(30) }, singleLine = true, label = { Text("IP address and port") })
        }
    }
    if (now.step == WatchInstall.Step.PORT) {
        var port by remember { mutableStateOf("") }
        OutlinedTextField(port, { port = it.take(5) }, singleLine = true, label = { Text("Port") }, keyboardOptions = numbers)
        MainButton("Install", null, port.isNotBlank()) { install.connect(port) }
    }
    if (!now.isBusy) Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        if (now.step == WatchInstall.Step.CODE) MainButton("Install", null, code.isNotBlank()) { install.start(code, address) }
        PanelButton("Close", onClick = onClose)
    }
}

private fun watchText(w: WatchView?) = when (w?.state) {
    null -> "No watch is connected to this phone. Check Bluetooth on both, and your watch's own app here."
    WatchView.State.SILENT -> "Connected to this phone. TuneLink on it hasn't been in touch: open it there."
    WatchView.State.CLOSED -> "Ready. TuneLink isn't open on it now."
    WatchView.State.OPEN -> "TuneLink is open on it and connected."
    WatchView.State.UNREACHED -> "TuneLink on it is asking, but the answers don't arrive. Restart the watch."
}

/** A plain button on a panel, where the usual colour of one wouldn't show. */
@Composable
fun PanelButton(text: String, icon: ImageVector? = null, isEnabled: Boolean = true, onClick: () -> Unit) {
    Button(
        onClick, enabled = isEnabled,
        colors = ButtonDefaults.buttonColors(containerColor = look.raised, contentColor = look.text),
    ) { ButtonContent(text, icon) }
}

private fun statusText(d: DeviceView, radio: Radio) = when {
    d.status == Status.REFUSED -> "The PC didn't accept this phone. Scan a new code there."
    d.isSyncing -> "Syncing"
    d.isConnected && d.isOnWifi -> if (d.isOnBluetooth) "Connected over Bluetooth and Wi-Fi" else "Connected over Wi-Fi"
    d.isConnected -> "Connected over Bluetooth"
    radio != Radio.READY && !d.hasNetwork -> "Not connected"
    d.status == Status.CONNECTING -> "Looking for it"
    d.hasNetwork -> "Not in reach. Is TuneLink open on the PC, and are both on the same network? If so, scan a new code."
    else -> "Not in reach. Is TuneLink open on the PC?"
}

/** A sync would remove a lot. Nothing has happened yet. */
@Composable
private fun Question(app: App, peer: Peer, r: Removals) {
    val what = listOfNotNull(
        songsText(r.tracks.size).takeIf { r.tracks.isNotEmpty() },
        "${r.playlists.size} playlist${if (r.playlists.size == 1) "" else "s"}".takeIf { r.playlists.isNotEmpty() },
        "${r.items} playlist entries".takeIf { r.items > 0 },
    ).joinToString(", ")
    AlertDialog(
        onDismissRequest = {}, containerColor = look.surface,
        title = { Text("Remove these here too?") },
        text = {
            val names = (r.playlists + r.tracks).take(6).joinToString("\n") { "• $it" }
            Text("On ${peer.name}, a lot was removed: $what.\n\n$names")
        },
        confirmButton = { TextButton({ app.devices.answer(peer, remove = true) }) { Text("Remove here too") } },
        dismissButton = { TextButton({ app.devices.answer(peer, remove = false) }) { Text("Keep everything") } },
    )
}

// --- pairing -----------------------------------------------------------------------------------

@Composable
fun ScanPage(app: App, nav: Nav) {
    var mayUseCamera by remember { mutableStateOf<Boolean?>(null) }
    val ask = LocalPlatform.current.rememberPermission(Permission.CAMERA) { mayUseCamera = it }
    var code by remember { mutableStateOf<PairingCode?>(null) }
    var problem by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val isTaken = remember { AtomicBoolean() } // the camera sees the same code many times a second
    LaunchedEffect(Unit) { ask() }

    fun pair(c: PairingCode, address: String? = c.bluetoothAddress) {
        scope.launch {
            try {
                app.devices.pair(c, address)
                app.say("Connected to ${c.name}")
                nav.back()
            } catch (_: HandshakeFailed) {
                problem = "The PC didn't accept the code. It works once and for two minutes, so show a new one there."
            } catch (_: IOException) {
                problem = when {
                    c.networkAddresses.isEmpty() && app.devices.radio.value != Radio.READY ->
                        "This PC connects over Bluetooth. Switch that on here and allow it, then scan a new code."
                    c.networkAddresses.isEmpty() -> "The PC couldn't be reached. Is Bluetooth on there, and is it close by?"
                    !app.devices.usesWifi.value -> "This PC connects over Wi-Fi. Switch on “Use Wi-Fi too” in Settings, under Devices, first."
                    app.homeNetwork.isOnVpn() -> "The PC couldn't be reached, and a VPN is on. Allow local network access in the " +
                        "VPN's settings, or switch it off to try. If that doesn't help, the firewall on the PC may be blocking " +
                        "TuneLink, which is called Python there."
                    else -> "The PC couldn't be reached. Is this phone on the same network? If so, the firewall on the PC " +
                        "may be blocking TuneLink, which is called Python there."
                }
            }
        }
    }

    fun again() {
        code = null
        problem = null
        isTaken.set(false)
    }

    Column(Modifier.fillMaxSize()) {
        PageBar(nav, "Scan the PC's code")
        val c = code
        when {
            problem != null -> Message("That didn't work", problem!!) { MainButton("Scan again", null) { again() } }
            c != null && c.bluetoothAddress == null && c.networkAddresses.isEmpty() -> ChoosePc(app, c) { pair(c.also { code = null }, it) }
            isTaken.get() && c != null -> {
                Loading()
                Message("Connecting to ${c.name}", if (c.bluetoothAddress == null) "Over your home network." else "Android may ask you to pair the two over Bluetooth. Accept it on both.")
            }
            mayUseCamera == false -> Message("The camera isn't allowed", "TuneLink needs it to read the code on your PC's screen.") {
                MainButton("Allow the camera", null, onClick = ask)
            }
            mayUseCamera == true -> {
                Message("Point the camera at the code", "On the PC, open Devices in TuneLink and add a phone.")
                LocalPlatform.current.Scanner(
                    onCode = { text ->
                        if (isTaken.compareAndSet(false, true)) {
                            scope.launch {
                                try {
                                    val found = PairingCode.parse(text)
                                    code = found
                                    if (found.bluetoothAddress != null || found.networkAddresses.isNotEmpty()) pair(found)
                                } catch (e: InvalidPairingCode) {
                                    problem = e.message?.replaceFirstChar { it.uppercase() } + "."
                                }
                            }
                        }
                    },
                    Modifier.weight(1f).fillMaxWidth().padding(16.dp).clip(RoundedCornerShape(20.dp)),
                )
            }
        }
    }
}

/** The code didn't say which computer to call, so the person picks it from those Android knows. */
@Composable
private fun ChoosePc(app: App, code: PairingCode, onChoose: (String) -> Unit) {
    val known = remember { app.devices.known() }
    if (known.isEmpty()) {
        Message("Pair ${code.name} first", "Pair it in Android's Bluetooth settings, then scan a new code.")
        return
    }
    Text("Which of these is ${code.name}?", Modifier.padding(16.dp), style = MaterialTheme.typography.titleMedium, color = look.text)
    for (pc in known) {
        Text(
            pc.name, Modifier.fillMaxWidth().clickable { onChoose(pc.address) }.padding(16.dp),
            style = MaterialTheme.typography.bodyLarge, color = look.text,
        )
    }
}
