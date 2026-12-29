import org.jetbrains.kotlin.gradle.dsl.JvmTarget

// Plain Kotlin on purpose: everything here builds and is tested without the Android SDK.
plugins {
    id("org.jetbrains.kotlin.jvm")
    id("ru.vyarus.animalsniffer")
}

dependencies {
    // Android gained X25519 and ChaCha20-Poly1305 only after version 8, so they come from here.
    implementation("org.bouncycastle:bcprov-jdk18on:1.87")
    // Android's own classes, to compile against. The phone provides the real ones.
    compileOnly("org.robolectric:android-all:8.0.0_r4-robolectric-r1")

    testImplementation("org.junit.jupiter:junit-jupiter:6.1.3")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
    testImplementation("org.xerial:sqlite-jdbc:3.18.0") // the SQLite that Android 8 has

    // Fails the build on any call that Android 8 doesn't have.
    signature("net.sf.androidscents.signature:android-api-level-26:8.0.0_r2@signature")
}

kotlin {
    compilerOptions {
        jvmTarget = JvmTarget.JVM_17
        allWarningsAsErrors = true
    }
}
java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

animalsniffer { sourceSets = listOf(project.sourceSets.main.get()) }

tasks.test {
    useJUnitPlatform()
    maxParallelForks = 4 // not threads: this old SQLite driver crashes when two start together
    val root = rootDir.parentFile
    // The tests talk to the real PC code. See android/README.md for what Python needs.
    inputs.dir(root.resolve("pc/src/tunelink")).withPathSensitivity(PathSensitivity.RELATIVE)
    inputs.dir(root.resolve("protocol")).withPathSensitivity(PathSensitivity.RELATIVE)
    systemProperty("tunelink.repo", root.path)
    systemProperty("tunelink.python", System.getenv("TUNELINK_PYTHON") ?: "python3")
    testLogging { exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
}

// The simulated phone database and the real PC code, for the tests of the other modules too.
val testKit by configurations.creating { isCanBeResolved = false }
val testKitJar by tasks.registering(Jar::class) {
    archiveClassifier = "test-kit"
    from(sourceSets.test.get().output) { include("tunelink/*.class", "META-INF/*.kotlin_module") }
}
artifacts { add("testKit", testKitJar) }
