import org.jetbrains.kotlin.gradle.dsl.JvmTarget

// Everything of the app that needs neither AndroidX nor a screen, so that it can be tested anywhere.
plugins {
    id("org.jetbrains.kotlin.jvm")
    id("ru.vyarus.animalsniffer")
}

dependencies {
    api(project(":core"))
    api("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.11.0")
    implementation("com.google.zxing:core:3.6.0")
    api("com.squareup.okhttp3:okhttp:4.12.1") // the one that Coil brings
    compileOnly("org.robolectric:android-all:16-robolectric-13921718-2")

    testImplementation("org.junit.jupiter:junit-jupiter:6.1.3")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
    testImplementation("org.xerial:sqlite-jdbc:3.18.0")
    testImplementation(project(":core", "testKit"))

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

// The app has to show these: Settings, Licences.
tasks.processResources {
    into("tunelink/licences") { from(rootDir.resolveSibling("LICENSE"), rootDir.resolveSibling("licences/THIRD-PARTY.txt")) }
}

tasks.test {
    useJUnitPlatform()
    val root = rootDir.parentFile
    inputs.dir(root.resolve("pc/src/tunelink")).withPathSensitivity(PathSensitivity.RELATIVE)
    inputs.dir(rootDir.resolve("python")).withPathSensitivity(PathSensitivity.RELATIVE)
    systemProperty("tunelink.repo", root.path)
    systemProperty("tunelink.python", System.getenv("TUNELINK_PYTHON") ?: "python3")
    testLogging { exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
}
