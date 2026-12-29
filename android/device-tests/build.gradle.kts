// Runs core's own tests on a real Android system. Separate from the main build, which needs no SDK.
buildscript {
    repositories { mavenCentral() }
    dependencies { classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:2.5.0") } // the version core uses
}
plugins { id("com.android.library") version "9.5.0" }

android {
    namespace = "tunelink.device"
    compileSdk = 36
    defaultConfig {
        minSdk = 26
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    // Compiled here instead of used as a library, so that the tests can reach its internals.
    sourceSets.getByName("main").kotlin.directories.add("../core/src/main/kotlin")
    sourceSets.getByName("androidTest") {
        kotlin.directories.add("build/core-tests")
        assets.directories.add("../../protocol")
    }
    packaging.resources.excludes += setOf("META-INF/versions/9/OSGI-INF/MANIFEST.MF", "META-INF/LICENSE*")
}

dependencies {
    implementation("org.bouncycastle:bcprov-jdk18on:1.87")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
}
