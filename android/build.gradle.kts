// One place for the plugins, so that every module uses the same Kotlin.
buildscript {
    val hasAndroid = System.getenv("ANDROID_HOME") != null || file("local.properties").exists()
    repositories {
        gradlePluginPortal()
        mavenCentral()
        if (hasAndroid) google()
    }
    dependencies {
        classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:2.5.0")
        classpath("org.jetbrains.kotlin:compose-compiler-gradle-plugin:2.5.0")
        classpath("ru.vyarus:gradle-animalsniffer-plugin:2.0.1")
        if (hasAndroid) classpath("com.android.tools.build:gradle:9.5.0")
    }
}
