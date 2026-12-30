import org.jetbrains.kotlin.gradle.dsl.JvmTarget

// The screens. The app compiles these same files against Android's Compose. Here they are compiled
// against Compose for the desktop, which is on Maven Central, so they can be checked and drawn
// without the Android tools. Use only what both have.
plugins {
    id("org.jetbrains.kotlin.jvm")
    id("org.jetbrains.kotlin.plugin.compose")
}

val compose = "1.5.12" // the last one whose parts are all on Maven Central

dependencies {
    implementation(project(":phone"))
    implementation("org.jetbrains.compose.ui:ui-desktop:$compose")
    implementation("org.jetbrains.compose.foundation:foundation-desktop:$compose")
    implementation("org.jetbrains.compose.material3:material3-desktop:$compose")

    testImplementation("org.junit.jupiter:junit-jupiter:6.1.3")
    testImplementation("org.xerial:sqlite-jdbc:3.18.0")
    testImplementation(project(":core", "testKit"))
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
    testRuntimeOnly("org.jetbrains.skiko:skiko-awt-runtime-linux-x64:0.7.85.4")
}

kotlin {
    compilerOptions { jvmTarget = JvmTarget.JVM_17 }
    // shared: what the phone and the watch both use. watch: the watch's own pages, for the module of that name.
    sourceSets.main { kotlin.srcDirs("src/shared/kotlin", "src/watch/kotlin") }
}
java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

tasks.test {
    useJUnitPlatform()
    systemProperty("tunelink.repo", rootDir.parent)
    systemProperty("tunelink.python", System.getenv("TUNELINK_PYTHON") ?: "python3")
    inputs.dir(rootDir.resolveSibling("pc/src/tunelink")).withPathSensitivity(PathSensitivity.RELATIVE)
    inputs.file(rootDir.resolveSibling("docs/design.md")).withPathSensitivity(PathSensitivity.RELATIVE)
    systemProperty("pictures", layout.buildDirectory.dir("pictures").get().asFile.path)
    testLogging { exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
}
