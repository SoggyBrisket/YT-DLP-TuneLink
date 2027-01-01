import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

// Python for search and the account pages: the PC's own code, the helper that serves it, and what
// they need. The app unpacks it at first start.
val pythonZip by tasks.registering(PythonZip::class) {
    python = providers.environmentVariable("TUNELINK_PYTHON").orElse("python3")
    requirements = rootProject.file("python/requirements.txt")
    helper = rootProject.file("python/phone_helper.py")
    shared = rootProject.file("../pc/src")
    folder = layout.buildDirectory.dir("python-assets")
}

abstract class PythonZip @Inject constructor(private val exec: ExecOperations, private val files: FileSystemOperations) :
    DefaultTask() {
    @get:Input abstract val python: Property<String>
    @get:InputFile @get:PathSensitive(PathSensitivity.NONE) abstract val requirements: RegularFileProperty
    @get:InputFile @get:PathSensitive(PathSensitivity.NONE) abstract val helper: RegularFileProperty
    @get:InputDirectory @get:PathSensitive(PathSensitivity.RELATIVE) abstract val shared: DirectoryProperty
    @get:OutputDirectory abstract val folder: DirectoryProperty

    @TaskAction fun build() {
        val content = temporaryDir.resolve("content")
        files.delete { delete(content, folder) }
        exec.exec {
            commandLine(
                python.get(), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-compile",
                "--no-deps", "--only-binary=:all:", "--platform=any", "--python-version=3.12",
                "--require-hashes", "--target", content.path, "-r", requirements.get().asFile.path,
            )
        }
        files.copy {
            into(content)
            from(helper)
            from(shared) {
                include("tunelink/__init__.py", "tunelink/core/*.py", "tunelink/media/*.py")
            }
        }
        val zip = folder.get().asFile.resolve("python.zip").apply { parentFile.mkdirs() }
        ZipOutputStream(zip.outputStream()).use { out ->
            content.walkTopDown().filter { it.isFile && "bin" != it.parentFile.name }.sorted().forEach { f ->
                val entry = ZipEntry(f.relativeTo(content).invariantSeparatorsPath)
                entry.time = 315532800000L // always the same, so the same input gives the same file
                out.putNextEntry(entry)
                f.inputStream().use { it.copyTo(out) }
            }
        }
    }
}

// Builds the release version so that the tests can run on it, on a virtual phone.
val isForVirtualPhone = providers.gradleProperty("virtualPhone").isPresent

// The key that signs the app. It is never in the repository: see README.md.
val keyFile = providers.environmentVariable("TUNELINK_KEY_FILE").orNull

android {
    namespace = "tunelink.android"
    compileSdk { version = release(37) { minorApiLevel = 1 } } // Compose 1.13 and Coil ask for 37.1

    defaultConfig {
        applicationId = "app.tunelink"
        minSdk = 26
        targetSdk = 36 // 37 also needs ACCESS_LOCAL_NETWORK for Wi-Fi sync
        versionCode = 21
        versionName = "0.15.1"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    signingConfigs {
        if (keyFile != null) {
            create("release") {
                storeFile = file(keyFile)
                storePassword = System.getenv("TUNELINK_KEY_PASSWORD")
                keyAlias = "tunelink"
                keyPassword = System.getenv("TUNELINK_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        debug {
            applicationIdSuffix = ".test" // can be installed beside the real one
            ndk { abiFilters += listOf("arm64-v8a", "x86_64") } // x86_64 is for the virtual phone
        }
        release {
            // Not shrunk: what the tests saw is then what is installed. Most of the size is Python anyway.
            isMinifyEnabled = false
            ndk {
                abiFilters += "arm64-v8a"
                if (isForVirtualPhone) abiFilters += "x86_64"
            }
            signingConfig = signingConfigs.findByName("release")
        }
    }

    // The screens are compiled here again, against Android's Compose.
    sourceSets.named("main") {
        kotlin.directories += listOf("../screens/src/main/kotlin", "../screens/src/shared/kotlin", "../watch/src/shared/kotlin")
        java.directories += "src/spake2/java"
        res.directories += "src/icon/res" // the watch app has it too
    }

    // One small music file of each type.
    sourceSets.named("androidTest") { assets.directories += "../../pc/tests/data/import" }

    if (isForVirtualPhone) testBuildType = "release"

    buildFeatures {
        compose = true
        buildConfig = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    packaging {
        jniLibs.useLegacyPackaging = true // youtubedl-android starts programs from there
        resources.excludes += listOf("META-INF/*.kotlin_module", "META-INF/versions/9/OSGI-INF/MANIFEST.MF", "META-INF/LICENSE.md") // that one is Bouncy Castle's, which licences/ has
    }
}

androidComponents {
    onVariants { variant -> variant.sources.assets?.addGeneratedSourceDirectory(pythonZip) { it.folder } }
}

kotlin { compilerOptions { jvmTarget = JvmTarget.JVM_17 } }

dependencies {
    implementation(project(":phone"))
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")

    implementation(platform("androidx.compose:compose-bom:2026.12.00"))
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.13.1")
    implementation("androidx.core:core-ktx:1.20.0")

    implementation("androidx.window:window:1.5.0")

    implementation("androidx.media3:media3-exoplayer:1.11.2")
    implementation("androidx.media3:media3-session:1.11.2")
    implementation("androidx.camera:camera-camera2:1.7.0")
    implementation("androidx.camera:camera-lifecycle:1.7.0")
    implementation("androidx.camera:camera-view:1.7.0")
    implementation("io.coil-kt.coil3:coil-compose:3.7.0")
    implementation("io.coil-kt.coil3:coil-network-okhttp:3.7.0")
    implementation("org.microg.gms:play-services-wearable:0.3.14.250932") // reaches the watch: see watch/
    implementation("com.flyfishxu:kadb:2.2.0") { // installs on the watch from here
        exclude("com.github.Flyfish233", "spake2-java") // only on JitPack, which builds it anew: its three files are in src/spake2
    }
    implementation("cafe.cryptography:curve25519-elisabeth:0.1.0") // both for src/spake2
    implementation("cafe.cryptography:ed25519-elisabeth:0.1.0")
    implementation("org.bouncycastle:bcpkix-jdk18on:1.87") // the same version as :core's
    implementation("io.github.junkfood02.youtubedl-android:library:0.18.1")

    androidTestImplementation(platform("androidx.compose:compose-bom:2026.12.00"))
    androidTestImplementation("androidx.compose.ui:ui-test-junit4")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
    androidTestImplementation("androidx.test.uiautomator:uiautomator:2.4.1")
    debugImplementation("androidx.compose.ui:ui-test-manifest")
}
