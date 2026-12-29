// The app itself needs Google's Android tools. Without them everything else still builds and is tested.
val hasAndroid = System.getenv("ANDROID_HOME") != null || file("local.properties").exists()

pluginManagement {
    repositories {
        gradlePluginPortal()
        mavenCentral()
    }
}
dependencyResolutionManagement {
    repositories {
        mavenCentral()
        if (System.getenv("ANDROID_HOME") != null || file("local.properties").exists()) google()
    }
}
rootProject.name = "TuneLink"
include(":core", ":phone", ":screens")
if (hasAndroid) include(":app", ":watch")
