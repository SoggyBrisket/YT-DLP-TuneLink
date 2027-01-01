package tunelink.android

import android.Manifest
import android.bluetooth.BluetoothAdapter
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import android.provider.Settings
import android.webkit.CookieManager
import android.webkit.WebView
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.UseCaseGroup
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color as ComposeColor
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.window.layout.FoldingFeature
import androidx.window.layout.WindowInfoTracker
import coil3.SingletonImageLoader
import coil3.compose.AsyncImage
import coil3.request.ImageRequest
import coil3.request.allowHardware
import coil3.toBitmap
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import tunelink.media.Chosen
import tunelink.phone.ChosenFiles
import tunelink.phone.ChosenFolder
import tunelink.scan.CodeReader
import tunelink.ui.Fold
import tunelink.ui.Permission
import tunelink.ui.Platform

class AndroidPlatform(private val activity: ComponentActivity) : Platform {
    override val version: String get() = BuildConfig.VERSION_NAME

    @Composable
    override fun WebPicture(url: String, modifier: Modifier, onFailed: () -> Unit) = AsyncImage(
        model = url, contentDescription = null, modifier = modifier, contentScale = ContentScale.Crop, onError = { onFailed() },
    )

    override suspend fun averageColor(url: String): ComposeColor? {
        val request = ImageRequest.Builder(activity).data(url).size(16).allowHardware(false).build()
        val bitmap = SingletonImageLoader.get(activity).execute(request).image?.toBitmap() ?: return null
        val pixels = IntArray(bitmap.width * bitmap.height)
        bitmap.getPixels(pixels, 0, bitmap.width, 0, 0, bitmap.width, bitmap.height)
        fun average(of: (Int) -> Int) = pixels.map(of).average().toInt()
        return ComposeColor(average(Color::red), average(Color::green), average(Color::blue))
    }

    @Composable
    override fun safeArea(): PaddingValues = WindowInsets.safeDrawing.asPaddingValues()

    /** The app's theme can differ from the phone's own, which Android goes by unless told. */
    @Composable
    override fun SystemBars(isDark: Boolean) = LaunchedEffect(isDark) {
        val clear = Color.TRANSPARENT
        val style = if (isDark) SystemBarStyle.dark(clear) else SystemBarStyle.light(clear, clear)
        activity.enableEdgeToEdge(style, style)
    }

    @Composable
    override fun OnBack(isEnabled: Boolean, back: () -> Unit) = BackHandler(isEnabled, back)

    @Composable
    override fun fold(): Fold? {
        val layouts = remember { WindowInfoTracker.getOrCreate(activity).windowLayoutInfo(activity) }
        val layout by layouts.collectAsState(null)
        val fold = layout?.displayFeatures.orEmpty().filterIsInstance<FoldingFeature>().firstOrNull {
            it.state == FoldingFeature.State.HALF_OPENED && it.orientation == FoldingFeature.Orientation.HORIZONTAL
        } ?: return null
        val height = LocalView.current.rootView.height
        return with(LocalDensity.current) { Fold(fold.bounds.top.toDp(), (height - fold.bounds.bottom).toDp()) }
    }

    // --- permissions ---------------------------------------------------------------------------

    @Composable
    override fun rememberPermission(which: Permission, onAnswer: (Boolean) -> Unit): () -> Unit {
        val name = when (which) {
            Permission.CAMERA -> Manifest.permission.CAMERA
            Permission.BLUETOOTH -> if (Build.VERSION.SDK_INT >= 31) Manifest.permission.BLUETOOTH_CONNECT else null
        }
        val asked = remember { BooleanArray(1) }
        val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { isAllowed ->
            // Refused twice, Android answers no without asking. Only its settings can change that.
            if (!isAllowed && asked[0] && !activity.shouldShowRequestPermissionRationale(name!!)) openAppSettings()
            asked[0] = true
            if (which == Permission.BLUETOOTH) (activity.application as TuneLinkApplication).run { dialer.refresh(); ears.refresh() }
            onAnswer(isAllowed)
        }
        return {
            if (name == null || activity.checkSelfPermission(name) == PackageManager.PERMISSION_GRANTED) onAnswer(true)
            else launcher.launch(name)
        }
    }

    @Composable
    override fun rememberMusicPicker(folder: Boolean, onChosen: (Chosen) -> Unit): () -> Unit {
        val resolver = activity.applicationContext.contentResolver
        val files = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { chosen ->
            if (chosen.isNotEmpty()) onChosen(ChosenFiles(resolver, chosen))
        }
        val tree = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { chosen ->
            if (chosen != null) onChosen(ChosenFolder(resolver, chosen))
        }
        return {
            try {
                // Some places call Ogg files "application/ogg".
                if (folder) tree.launch(MUSIC_FOLDER) else files.launch(arrayOf("audio/*", "application/ogg"))
            } catch (_: ActivityNotFoundException) {
                // A device without Android's file picker.
            }
        }
    }

    @Composable
    override fun rememberBackupSaver(onChosen: (open: () -> OutputStream) -> Unit): (String) -> Unit {
        val resolver = activity.applicationContext.contentResolver
        val place = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/json")) { chosen ->
            // "wt" also cuts off the rest of a longer file that was there.
            if (chosen != null) onChosen { resolver.openOutputStream(chosen, "wt") ?: throw IOException("no such file") }
        }
        return { name -> launch(place, name) }
    }

    @Composable
    override fun rememberBackupPicker(onChosen: (open: () -> InputStream) -> Unit): () -> Unit {
        val resolver = activity.applicationContext.contentResolver
        val file = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { chosen ->
            if (chosen != null) onChosen { resolver.openInputStream(chosen) ?: throw IOException("no such file") }
        }
        return { launch(file, arrayOf("*/*")) } // places differ in what they call a JSON file
    }

    private fun <T> launch(page: ActivityResultLauncher<T>, with: T) = try {
        page.launch(with)
    } catch (_: ActivityNotFoundException) {
        // A device without Android's file picker.
    }

    private fun openAppSettings() {
        val page = Uri.fromParts("package", activity.packageName, null)
        activity.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, page))
    }

    override fun switchBluetoothOn() {
        try {
            activity.startActivity(Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE))
        } catch (_: ActivityNotFoundException) {
            // No Bluetooth settings on this device.
        } catch (_: SecurityException) {
            // The permission was taken away meanwhile.
        }
    }

    // --- the camera ----------------------------------------------------------------------------

    @Composable
    override fun Scanner(onCode: (String) -> Unit, modifier: Modifier) {
        val view = remember {
            PreviewView(activity).apply { implementationMode = PreviewView.ImplementationMode.COMPATIBLE }
        }
        DisposableEffect(Unit) {
            val worker = Executors.newSingleThreadExecutor()
            val reader = CodeReader()
            val provider = ProcessCameraProvider.getInstance(activity)
            var isGone = false
            provider.addListener({
                if (isGone) return@addListener
                val preview = Preview.Builder().build().apply { surfaceProvider = view.surfaceProvider }
                val analysis = ImageAnalysis.Builder()
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST).build()
                analysis.setAnalyzer(worker) { picture -> picture.use { read(it, reader) }?.let(onCode) }
                val group = UseCaseGroup.Builder().addUseCase(preview).addUseCase(analysis).build()
                val cameras = provider.get()
                val camera = listOf(CameraSelector.DEFAULT_BACK_CAMERA, CameraSelector.DEFAULT_FRONT_CAMERA)
                    .firstOrNull(cameras::hasCamera) ?: return@addListener
                cameras.unbindAll()
                cameras.bindToLifecycle(activity, camera, group)
            }, ContextCompat.getMainExecutor(activity))
            onDispose {
                isGone = true
                if (provider.isDone) provider.get().unbindAll()
                worker.shutdown()
            }
        }
        AndroidView({ view }, modifier)
    }

    /** The first plane is the brightness, which is all a QR code needs. */
    private fun read(picture: ImageProxy, reader: CodeReader): String? {
        val plane = picture.planes[0]
        val data = ByteArray(plane.rowStride * picture.height)
        plane.buffer.get(data, 0, minOf(data.size, plane.buffer.remaining())) // the last row can be shorter
        return reader.read(data, plane.rowStride, picture.width, picture.height)
    }

    // --- YouTube's sign-in -----------------------------------------------------------------------

    @Composable
    override fun SignInPage(onSignIn: (String) -> Unit, modifier: Modifier) {
        val view = remember { WebView(activity) }
        val isSignedIn = remember { AtomicBoolean() }
        LaunchedEffect(Unit) {
            view.setBackgroundColor(Color.WHITE)
            SignInBrowser.prepare(view) { found ->
                isSignedIn.set(true)
                onSignIn(found)
            }
            // Start clean, so that an earlier half-finished try isn't in the way.
            CookieManager.getInstance().removeAllCookies { view.loadUrl(SignInBrowser.SIGN_IN) }
        }
        DisposableEffect(Unit) {
            onDispose {
                view.stopLoading()
                view.destroy()
                // Once signed in, it stays in the app's own storage: only a browser can renew it.
                if (isSignedIn.get()) CookieManager.getInstance().flush() else SignInBrowser.clear()
            }
        }
        AndroidView({ view }, modifier)
    }

    private companion object {
        /** Where the picker starts: Android doesn't let anyone choose the whole storage or Download. */
        val MUSIC_FOLDER: Uri = DocumentsContract.buildDocumentUri("com.android.externalstorage.documents", "primary:Music")
    }
}
