package tunelink.android

import android.app.Application
import android.content.Intent
import android.os.Build
import android.os.SystemClock
import coil3.ImageLoader
import coil3.SingletonImageLoader
import coil3.annotation.ExperimentalCoilApi
import coil3.disk.DiskCache
import coil3.disk.directory
import coil3.network.ConnectivityChecker
import coil3.network.okhttp.OkHttpNetworkFetcherFactory
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import tunelink.App
import tunelink.Settings
import tunelink.core.AndroidDatabase
import tunelink.core.AudioFolder
import tunelink.core.Store
import tunelink.headset.HeadsetDesk
import tunelink.link.IdentityFile
import tunelink.link.LinkConnector
import tunelink.media.HelperSongFiles
import tunelink.media.HelperYouTube
import tunelink.media.PictureLog
import tunelink.media.pictureClient
import tunelink.phone.BluetoothDialer
import tunelink.phone.BluetoothEars
import tunelink.phone.PreferenceValues
import tunelink.phone.SongDecoder
import tunelink.phone.WifiSockets
import tunelink.phone.shrinkCover
import tunelink.ui.Nav
import tunelink.update.Releases
import tunelink.update.Updates
import tunelink.update.WATCH_APP
import tunelink.watch.WatchDesk
import tunelink.watch.WatchInstall
import tunelink.wear.PlayLine
import tunelink.wifi.HomeNetwork

/** Builds the app's parts once, off the main thread. */
class TuneLinkApplication : Application() {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    val isOnScreen = MutableStateFlow(false)
    val settings by lazy { Settings(PreferenceValues(this)) }
    val dialer by lazy { BluetoothDialer(this) }
    val ears by lazy { BluetoothEars(this) }
    val player by lazy { AndroidPlayer(this, scope) }

    val updater by lazy {
        UpdateReceiver.updater(this, ::showWhenSeen, refused = { problem ->
            scope.launch { app.first { it != null }!!.updates?.refused(problem) }
        })
    }

    /** Android doesn't let an app open a page while it is out of sight. */
    private fun showWhenSeen(page: Intent) {
        scope.launch(Dispatchers.Main) {
            isOnScreen.first { it }
            startActivity(page.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }

    /** For TuneLink on a watch. Ask only once [app] is there. */
    val watch: WatchDesk get() = app.value!!.watch!!

    /** Here, so that it outlives the activity when Android makes that anew. */
    val nav by lazy { Nav() }

    private val built = MutableStateFlow<App?>(null)

    /** Null for a moment after the start. */
    val app: StateFlow<App?> = built.asStateFlow()

    private val pictures = PictureLog()

    @OptIn(ExperimentalCoilApi::class)
    override fun onCreate() {
        super.onCreate()
        SingletonImageLoader.setSafe { context ->
            val most = settings.pictureSpace.state.value.takeIf { it > 0 } ?: Long.MAX_VALUE
            // The folder that Coil uses by itself, which earlier versions of the app left to it.
            val cache = DiskCache.Builder().directory(context.cacheDir.resolve("coil3_disk_cache")).maxSizeBytes(most)
            // Coil would ask for nothing while Android calls the network offline, which it can do with a VPN that works.
            val web = OkHttpNetworkFetcherFactory(callFactory = { pictureClient(pictures) }, connectivityChecker = { ConnectivityChecker.ONLINE })
            ImageLoader.Builder(context).diskCache { cache.build() }.components { add(web) }.build()
        }
        scope.launch(Dispatchers.IO) {
            val store = Store(AndroidDatabase(this@TuneLinkApplication))
            val audio = AudioFolder(File(filesDir, "audio"), store)
            val identity = IdentityFile(File(filesDir, "identity")).loadOrCreate()
            val runtime = PythonRuntime(this@TuneLinkApplication)
            val wifi = WifiSockets(this@TuneLinkApplication) { built.value?.devices?.connectNow() }
            val app = App(
                scope = scope,
                store = store,
                audio = audio,
                connector = LinkConnector(identity, store, audio, Build.MODEL),
                dialer = dialer,
                settings = settings,
                youtube = HelperYouTube(runtime.helper, SignInBrowser(this@TuneLinkApplication)),
                songFiles = HelperSongFiles(runtime.helper),
                shrink = ::shrinkCover,
                isActive = combine(isOnScreen, player.state) { seen, p -> seen || p.isPlaying }
                    .stateIn(scope, SharingStarted.Eagerly, false),
                // The debug version is another app to Android, so a release can't replace it.
                updates = if (BuildConfig.DEBUG) null else Updates(
                    scope, settings, BuildConfig.VERSION_NAME, Releases(), updater, File(cacheDir, "update"),
                ),
                homeNetwork = HomeNetwork(wifi::open, wifi::isOnVpn),
                listening = SongDecoder,
                pictures = pictures,
                makePlayer = { player.also { p -> p.use(it) } },
            )
            val line = PlayLine(this@TuneLinkApplication)
            app.headset = HeadsetDesk(scope, settings, ears, app.devices, line).also { it.start() }
            app.watch = WatchDesk(app, line, PhoneLoudness(this@TuneLinkApplication), SmallCovers(this@TuneLinkApplication), Dispatchers.Main, SystemClock::elapsedRealtime)
            if (Build.VERSION.SDK_INT >= 29) {
                app.watchInstall = WatchInstall(
                    scope, WirelessDebugging(this@TuneLinkApplication), Releases(name = WATCH_APP), File(cacheDir, "watch"), wifi::isOnVpn,
                )
            }
            app.start()
            built.value = app
            launch { runtime.keepCurrent() }
            launch {
                combine(app.downloads.batch, app.imports.state) { b, i -> DownloadService.isNeeded(b, i) }.distinctUntilChanged()
                    .collect { if (it) DownloadService.start(this@TuneLinkApplication) }
            }
            app.devices.view.map { all -> all.any { it.isConnected } }.distinctUntilChanged()
                .collect { if (it) LinkService.start(this@TuneLinkApplication) }
        }
    }
}
