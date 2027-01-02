package tunelink.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.roundToInt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import tunelink.App
import tunelink.Storage
import tunelink.media.AccountInfo
import tunelink.media.MediaFailed
import tunelink.media.PictureReport
import tunelink.media.Translations
import tunelink.play.PlayedSongs
import tunelink.play.Sleep
import tunelink.play.SleepTimer

enum class SettingsTab(val title: String) {
    PLAYBACK("Playback"), ACCOUNT("Account"), DEVICES("Devices"), STORAGE("Storage"), APPEARANCE("Appearance"), ABOUT("About")
}

/** Each tab is a few panels. Give a panel a [Heading] only if its tab has more than one. */
@Composable
fun SettingsPage(app: App, nav: Nav) {
    val theme by app.settings.theme.state.collectAsState()
    val copies by app.settings.copyFromPc.state.collectAsState()
    val stays by app.settings.stayConnected.state.collectAsState()
    val inTurn by app.settings.downloadInTurn.state.collectAsState()
    val fills by app.settings.fillWaits.state.collectAsState()
    val evens by app.settings.evenVolume.state.collectAsState()
    val looks by app.settings.lookForUpdates.state.collectAsState()
    val lrclib by app.settings.lrclib.state.collectAsState()
    val wifi by app.devices.usesWifi.collectAsState()
    val tab = nav.settingsTab
    val names = rememberLazyListState(maxOf(0, tab.ordinal - 1))
    LaunchedEffect(tab) { names.animateScrollToItem(maxOf(0, tab.ordinal - 1)) }
    Column {
        PageBar(nav, "Settings")
        LazyRow(state = names, contentPadding = PaddingValues(horizontal = room.margin), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(SettingsTab.entries) { t -> Chip(t.title, t == tab) { nav.settingsTab = t } }
        }
        // By tab, so that each one starts at its top.
        LazyColumn(state = remember(tab) { LazyListState() }) {
            when (tab) {
                SettingsTab.PLAYBACK -> {
                    item { Heading("Songs") }
                    item {
                        Panel {
                            Toggle(
                                "Play songs from YouTube when the queue reaches them",
                                "Off, songs that aren't on this phone or a connected PC are skipped.", inTurn,
                            ) { app.settings.downloadInTurn.set(it) }
                            Toggle(
                                "Play a saved song while the first one loads",
                                "A song from YouTube can take up to 40 seconds to start. If nothing plays meanwhile, a song you saved " +
                                    "does. A song that already plays always goes on until the one you picked can start.", fills,
                            ) { app.settings.fillWaits.set(it) }
                        }
                    }
                    item { Heading("Even volume") }
                    item {
                        Panel {
                            Toggle(
                                "Play all songs about equally loud",
                                "Loud songs are turned down to the level of quieter ones. Your music files are never changed.", evens,
                            ) { app.settings.evenVolume.set(it) }
                        }
                    }
                    item { Heading("Sleep timer") }
                    item { SleepPanel(app) }
                    item { Heading("Lyrics") }
                    item {
                        Panel {
                            Toggle(
                                "Also look for lyrics on LRCLIB",
                                "Lyrics come from YouTube Music first. If it has none that follow the song, lrclib.net, a free lyrics site, is sent the " +
                                    "song's title, artist, album and length. Nothing about you or your YouTube account is sent.", lrclib,
                            ) { app.extras.setLrclib(it) }
                            TranslateTo(app)
                        }
                    }
                }
                SettingsTab.ACCOUNT -> item { AccountPanel(app, nav) }
                SettingsTab.DEVICES -> item {
                    Panel {
                        Toggle("Connect by itself", "Looks for your PC while the app is open or playing.", stays) {
                            app.settings.stayConnected.set(it)
                        }
                        Toggle("Use Wi-Fi too", "Faster than Bluetooth when both are on the same network, and just as private. A PC without Bluetooth needs it.", wifi) {
                            app.scope.launch { app.devices.setUsesWifi(it) }
                        }
                        Toggle("Copy songs from the PC", "Every song in your library is copied to this phone while connected, except those at -100.", copies) {
                            app.settings.copyFromPc.set(it)
                            if (it) app.devices.syncNow()
                        }
                    }
                }
                SettingsTab.STORAGE -> {
                    item { Heading("Songs and pictures") }
                    item { StoragePanel(app) }
                    item { Heading("Backup") }
                    item { BackupPanel(app) }
                }
                SettingsTab.APPEARANCE -> {
                    item { Heading("Theme") }
                    item {
                        LazyRow(contentPadding = PaddingValues(horizontal = room.margin), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            val isMatching = LOOKS.none { it.id == theme }
                            item { Swatch("Match phone", LOOKS.take(2), isMatching) { app.settings.theme.set(MATCH_PHONE) } }
                            items(LOOKS) { l -> Swatch(l.name, listOf(l), theme == l.id) { app.settings.theme.set(l.id) } }
                        }
                    }
                }
                SettingsTab.ABOUT -> {
                    item {
                        Panel {
                            Text("TuneLink ${LocalPlatform.current.version}", color = look.text, style = MaterialTheme.typography.bodyLarge)
                            Text(
                                "Songs come from YouTube through yt-dlp. Your library stays on your own devices.",
                                color = look.muted, style = MaterialTheme.typography.bodySmall,
                            )
                            PanelButton("Licences") { nav.open(Route.Licences) }
                        }
                    }
                    app.updates?.let { updates ->
                        item { Heading("Updates") }
                        item {
                            Panel {
                                Toggle("Look for new versions", "Asks GitHub a few times a day. Nothing is installed until you press Update.", looks) {
                                    app.settings.lookForUpdates.set(it)
                                }
                                UpdateStatus(updates)
                            }
                        }
                    }
                }
            }
            item { Spacer(Modifier.height(24.dp)) }
        }
    }
}

@Composable
fun Toggle(title: String, text: String, isOn: Boolean, modifier: Modifier = Modifier, onChange: (Boolean) -> Unit) {
    Row(
        modifier.fillMaxWidth().clickable(role = Role.Switch) { onChange(!isOn) },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f).padding(end = 12.dp)) {
            Text(title, style = MaterialTheme.typography.bodyLarge, color = look.text)
            Text(text, style = MaterialTheme.typography.bodySmall, color = look.muted)
        }
        Switch(isOn, onChange)
    }
}

@Composable
private fun SleepPanel(app: App) {
    val sleep by app.sleep.state.collectAsState()
    Panel {
        Text(
            when (val s = sleep) {
                Sleep.Off -> "Fall asleep to music"
                is Sleep.After -> "Stops at " + "%tH:%<tM".format(s.until)
                Sleep.AtSongEnd -> "Stops when this song ends"
            },
            style = MaterialTheme.typography.bodyLarge, color = look.text,
        )
        Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Chip("Off", sleep == Sleep.Off) { app.sleep.off() }
            for (n in SleepTimer.MINUTES) Chip("$n min", (sleep as? Sleep.After)?.minutes == n) { app.sleep.after(n) }
            Chip("End of song", sleep == Sleep.AtSongEnd) { app.sleep.atSongEnd() }
        }
        Text(
            "Pauses the music on this phone when the time is up. Tap the time again to start it over. It works once, then it's off.",
            style = MaterialTheme.typography.bodySmall, color = look.muted,
        )
    }
}

@Composable
private fun TranslateTo(app: App) {
    val chosen by app.settings.translateTo.state.collectAsState()
    var isOpen by remember { mutableStateOf(false) }
    val phones = "Same as phone (${Translations.LANGUAGES[Translations.language("")]})"
    Box(Modifier.fillMaxWidth()) {
        Column(Modifier.fillMaxWidth().clickable(onClickLabel = "Choose a language") { isOpen = true }) {
            Text("Translate lyrics to", style = MaterialTheme.typography.bodyLarge, color = look.text)
            Text(Translations.LANGUAGES[chosen] ?: phones, style = MaterialTheme.typography.bodyMedium, color = look.accent)
            Text(
                "The Translate button above a song's lyrics sends their words to Google Translate, without your account, and " +
                    "shows each line in your language under the original. The translation is kept on this phone.",
                style = MaterialTheme.typography.bodySmall, color = look.muted,
            )
        }
        DropdownMenu(isOpen, { isOpen = false }, Modifier.background(look.surface)) {
            for ((code, name) in listOf("" to phones) + Translations.LANGUAGES.toList()) {
                DropdownMenuItem({ Text(name, color = if (code == chosen) look.accent else look.text) }, {
                    isOpen = false
                    app.settings.translateTo.set(code)
                })
            }
        }
    }
}

/** A theme in small. "Match phone" shows the two it switches between. */
@Composable
private fun Swatch(name: String, looks: List<Look>, isOn: Boolean, onChoose: () -> Unit) {
    Column(
        Modifier.width(100.dp).semantics { selected = isOn }.clickable(role = Role.RadioButton, onClick = onChoose),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        val edge = if (isOn) look.accent else look.line
        Row(Modifier.fillMaxWidth().height(72.dp).clip(Corners.panel).border(if (isOn) 3.dp else 1.dp, edge, Corners.panel)) {
            for (l in looks) {
                Column(Modifier.weight(1f).fillMaxHeight().background(l.background).padding(12.dp), Arrangement.SpaceBetween) {
                    Box(Modifier.width(if (looks.size == 1) 44.dp else 24.dp).height(7.dp).clip(CircleShape).background(l.text))
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Box(Modifier.size(20.dp).clip(CircleShape).background(l.accent))
                        if (looks.size == 1) Box(Modifier.size(20.dp).clip(CircleShape).background(l.raised))
                    }
                }
            }
        }
        Row(Modifier.padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            if (isOn) Icon(Icons.Check, null, Modifier.size(14.dp).padding(end = 2.dp), tint = look.accent)
            Text(name, maxLines = 1, style = MaterialTheme.typography.labelMedium, color = if (isOn) look.text else look.muted)
        }
    }
}

@Composable
private fun StoragePanel(app: App) {
    val library by app.library.view.collectAsState()
    val played by app.played.state.collectAsState()
    val storage by produceState<Storage?>(null, library, played) { value = withContext(Dispatchers.IO) { app.storage() } }
    val kept by app.settings.playedSongs.state.collectAsState()
    var chosen by remember(kept) { mutableStateOf(kept) } // counts once the finger is lifted
    val space by app.settings.pictureSpace.state.collectAsState()
    val web by app.pictures.report.collectAsState()
    val s = storage
    Panel {
        if (s == null) return@Panel Text("One moment", color = look.muted)
        Text("${songsText(s.songs)} on this phone, ${sizeText(s.bytes)}", style = MaterialTheme.typography.bodyLarge, color = look.text)
        if (s.looseBytes > 0) {
            Text(
                "${sizeText(s.looseBytes)} of that is from songs that aren't in your library.",
                style = MaterialTheme.typography.bodySmall, color = look.muted,
            )
            PanelButton("Delete those songs") { app.clearLoose() }
        }
        Text("${songsText(s.played)} played but not saved, ${sizeText(s.playedBytes)}", style = MaterialTheme.typography.bodyLarge, color = look.text)
        Text("Keep the last $chosen played songs", style = MaterialTheme.typography.bodyLarge, color = look.text)
        Slider(
            chosen.toFloat(), { chosen = (it / PlayedSongs.KEEP_STEP).roundToInt() * PlayedSongs.KEEP_STEP },
            Modifier.semantics { contentDescription = "Played songs to keep" },
            valueRange = PlayedSongs.KEEP_CHOICE.run { first.toFloat()..last.toFloat() },
            steps = PlayedSongs.KEEP_CHOICE.run { (last - first) / PlayedSongs.KEEP_STEP - 1 },
            onValueChangeFinished = { if (chosen != kept) app.keepPlayed(chosen) },
        )
        Text(
            "The last $chosen songs you played without saving stay here for a while, so that playing them again " +
                "or saving them doesn't load them twice. With more, the oldest go. They aren't in your library and don't go to your PC.",
            style = MaterialTheme.typography.bodySmall, color = look.muted,
        )
        if (s.played > 0) PanelButton("Clear played songs") { app.scope.launch(Dispatchers.IO) { app.played.clear() } }
        Text("Space for pictures", style = MaterialTheme.typography.bodyLarge, color = look.text)
        Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            for ((name, bytes) in PICTURE_SPACE) Chip(name, space == bytes) { app.settings.pictureSpace.set(bytes) }
        }
        Text(
            "Pictures from searches and pages are kept so that they show at once. When the space is full, the oldest " +
                "go. Covers of songs in your library are kept with the songs and never removed for this. A new " +
                "choice counts from the next start of TuneLink.",
            style = MaterialTheme.typography.bodySmall, color = look.muted,
        )
        if (web.problems.isNotEmpty()) {
            Text("Trouble with pictures", style = MaterialTheme.typography.bodyLarge, color = look.text)
            Text(pictureTrouble(web), style = MaterialTheme.typography.bodySmall, color = look.muted)
        }
    }
}

/** For the person to read out or photograph, so that the cause can be found. */
internal fun pictureTrouble(report: PictureReport): String {
    val most = report.problems.entries.sortedByDescending { it.value }.take(MOST_TROUBLES).map { (what, times) -> "$what ($times×)" }
    return (listOf("Since the start, ${report.loaded} loaded and ${report.failed} tries failed.") + most).joinToString("\n")
}

private const val MOST_TROUBLES = 6

private val PICTURE_SPACE =
    listOf("250 MB" to 250_000_000L, "1 GB" to 1_000_000_000L, "5 GB" to 5_000_000_000L, "No limit" to 0L)

fun sizeText(bytes: Long) = when {
    bytes >= 1_000_000_000 -> "%.1f GB".format(bytes / 1e9)
    else -> "%.1f MB".format(bytes / 1e6)
}

@Composable
private fun AccountPanel(app: App, nav: Nav) {
    val account by app.account.collectAsState()
    val forSongs by app.settings.accountForSongs.state.collectAsState()
    val scope = rememberCoroutineScope()
    LaunchedEffect(Unit) { app.lookAtAccount() }
    Panel {
        val a = account
        when (a?.state) {
            null -> Text("One moment", color = look.muted)
            AccountInfo.State.SIGNED_IN -> {
                Text("Signed in as ${a.name ?: "you"}", style = MaterialTheme.typography.bodyLarge, color = look.text)
                Toggle(
                    "Use my account for songs that need a sign-in",
                    "YouTube refuses some songs without a sign-in. TuneLink then asks once more with your account, for that " +
                        "song only. The same goes for each song of an album or playlist. Off, those songs can't be played or downloaded.",
                    forSongs,
                ) { app.settings.accountForSongs.set(it) }
                Text(RISK, style = MaterialTheme.typography.bodyMedium, color = look.text)
                if (forSongs) SongsAnHour(app)
                PublicTip { nav.open(Route.Search) }
                SignInHistory(a.history)
                PanelButton("Sign out") {
                    scope.launch {
                        try {
                            app.signOut()
                        } catch (e: MediaFailed) {
                            app.say(e.message.orEmpty())
                        }
                    }
                }
            }
            else -> {
                val hasEnded = a.state == AccountInfo.State.EXPIRED
                Text(
                    if (hasEnded) "Your YouTube sign-in has ended" else "Not signed in",
                    style = MaterialTheme.typography.bodyLarge, color = look.text,
                )
                Text(
                    "Optional. It shows your own mixes and playlists, and changes nothing in your account.",
                    style = MaterialTheme.typography.bodySmall, color = look.muted,
                )
                Text(RISK, style = MaterialTheme.typography.bodyMedium, color = look.text)
                MainButton(if (hasEnded) "Sign in again" else "Sign in", null) { nav.open(Route.SignIn) }
                PublicTip { nav.open(Route.Search) }
                SignInHistory(a.history)
            }
        }
    }
}

/** Says why a sign-in ended, in words that the person can pass on. */
@Composable
private fun SignInHistory(history: List<AccountInfo.Event>) {
    if (history.size < 2) return // it only began
    Text("What happened to your sign-in", style = MaterialTheme.typography.titleSmall, color = look.text)
    val day = remember { DateTimeFormatter.ofPattern("d MMM, HH:mm", Locale.ENGLISH).withZone(ZoneId.systemDefault()) }
    val lines = history.asReversed().joinToString("\n") { "${day.format(Instant.ofEpochMilli(it.atMillis))}: ${it.what}" }
    SelectionContainer { Text(lines, style = MaterialTheme.typography.bodySmall, color = look.muted) }
}

/** The texts and numbers are those of tunelink/media/fetch.py. */
@Composable
private fun SongsAnHour(app: App) {
    val most by app.settings.accountSongsAnHour.state.collectAsState()
    Text("At most $most songs an hour with your account", style = MaterialTheme.typography.bodyLarge, color = look.text)
    Slider(
        most.toFloat(), { app.settings.accountSongsAnHour.set((it / 10).roundToInt() * 10) },
        Modifier.semantics { contentDescription = "Songs an hour with my account" },
        valueRange = 10f..100f, steps = 8,
    )
    Text(
        when {
            most <= 30 -> "The lowest risk of these, but not zero. 30 is enough to listen without a break."
            most <= 60 -> "A higher risk. This is more than anyone listens to, so it can look like a program."
            else -> "The highest risk: YouTube may block your account, for a while or for good. Choose this only with an " +
                "account that you can do without."
        } + " Downloads use at most ${App.mostToKeep(most)} of them, so that songs still play.",
        style = MaterialTheme.typography.bodySmall, color = look.muted,
    )
}

@Composable
private fun PublicTip(onSearch: () -> Unit) {
    Text("Better: gather music from public playlists", style = MaterialTheme.typography.bodyLarge, color = look.text)
    Text(
        "Search for a playlist, or paste its link into the search. Open it and choose Download all in its menu. TuneLink reads public playlists " +
            "without your account, and uses it only for the songs that YouTube wants a sign-in for. Your own playlist " +
            "works too once it is public or unlisted on YouTube.",
        style = MaterialTheme.typography.bodySmall, color = look.muted,
    )
    PanelButton("Find a public playlist", onClick = onSearch)
}

private const val RISK = "Using an account with an app like this is a risk. YouTube can block it, for a while or for good, and " +
    "every song that is fetched with it adds to that."

/** First the risks, then YouTube's own sign-in page. */
@Composable
fun SignInPage(app: App, nav: Nav) {
    var hasAgreed by remember { mutableStateOf(false) }
    var isChecking by remember { mutableStateOf(false) }
    var problem by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    Column(Modifier.fillMaxSize()) {
        PageBar(nav, "Sign in to YouTube")
        when {
            problem != null -> Message("That didn't work", problem!!) { MainButton("Try again", null) { problem = null } }
            isChecking -> Message("Checking your sign-in", "This takes a moment.") { Loading() }
            !hasAgreed -> Column {
                Panel {
                    Text("Before you sign in", style = MaterialTheme.typography.titleMedium, color = look.text)
                    for (risk in RISKS) Text(risk, style = MaterialTheme.typography.bodyMedium, color = look.text)
                }
                Box(Modifier.padding(16.dp)) { MainButton("Continue to YouTube", null) { hasAgreed = true } }
            }
            else -> LocalPlatform.current.SignInPage(
                onSignIn = { cookies ->
                    if (!isChecking) {
                        isChecking = true
                        scope.launch {
                            try {
                                app.signIn(cookies)
                                app.say("Signed in as ${app.account.value?.name}")
                                nav.back()
                            } catch (e: MediaFailed) {
                                problem = e.message
                            }
                            isChecking = false
                        }
                    }
                },
                Modifier.weight(1f).fillMaxWidth(),
            )
        }
    }
}

private val RISKS = listOf(
    "YouTube doesn't offer a sign-in for apps like this one. Using an account this way can get it blocked, for a while or for good.",
    "TuneLink keeps that risk small. It only reads your pages, and uses your account for a song only if YouTube won't give it to you without a sign-in. A second Google account avoids the risk, but has its own mixes.",
    "The safest way to gather music is from public playlists. TuneLink reads those without your account.",
    "The sign-in stays on this phone, where other apps can't read it. It never goes to your PC.",
)
