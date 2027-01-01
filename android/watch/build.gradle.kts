import org.jetbrains.kotlin.gradle.dsl.JvmTarget

// The app on the watch: a remote control for the one on the phone. Both need the same id and the same key,
// or Play services don't let them talk.
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

val isForVirtualWatch = providers.gradleProperty("virtualPhone").isPresent
val keyFile = providers.environmentVariable("TUNELINK_KEY_FILE").orNull

android {
    namespace = "tunelink.watch.android"
    compileSdk { version = release(37) { minorApiLevel = 1 } }

    defaultConfig {
        applicationId = "app.tunelink"
        minSdk = 30 // Wear OS 3, the first on a Pixel Watch
        targetSdk = 36
        versionCode = 21 + (if (providers.gradleProperty("newer").isPresent) 1 else 0) // together with the phone's
        versionName = if (providers.gradleProperty("newer").isPresent) "0.1.0" else "0.15.1"
        // "newer" makes the app that the test of updates installs. Its name is old, so that it then finds an update itself.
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
        debug { applicationIdSuffix = ".test" }
        release {
            // Without what it never uses, the app is a fraction of the size, and so is every update. The tests need parts
            // that this takes out, so run-on-watch.sh also tries the small app by itself.
            isMinifyEnabled = !isForVirtualWatch
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "keep.pro")
            signingConfig = signingConfigs.findByName("release")
        }
    }

    sourceSets.named("main") {
        kotlin.directories += listOf("../screens/src/shared/kotlin", "../screens/src/watch/kotlin", "src/shared/kotlin")
        res.directories += "../app/src/icon/res"
    }

    if (isForVirtualWatch) testBuildType = "release"

    buildFeatures {
        compose = true
        buildConfig = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    packaging {
        dex.useLegacyPackaging = true // compressed: less to download
        resources.excludes += listOf("META-INF/*.kotlin_module", "META-INF/versions/9/OSGI-INF/MANIFEST.MF")
    }
}

kotlin { compilerOptions { jvmTarget = JvmTarget.JVM_17 } }

dependencies {
    implementation(project(":phone")) { exclude(group = "org.bouncycastle") } // only for the PC's connection
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
    implementation("org.microg.gms:play-services-wearable:0.3.14.250932")

    implementation(platform("androidx.compose:compose-bom:2026.12.00"))
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.13.1")
    implementation("androidx.core:core-ktx:1.20.0")

    androidTestImplementation(platform("androidx.compose:compose-bom:2026.12.00"))
    androidTestImplementation("androidx.compose.ui:ui-test-junit4")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
    androidTestImplementation("androidx.test.uiautomator:uiautomator:2.4.1")
}
