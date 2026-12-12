import java.util.Properties
import java.io.FileInputStream

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val brandingFile = rootProject.file(".branding.properties")
val branding = Properties()
if (brandingFile.exists()) {
    branding.load(FileInputStream(brandingFile))
}

val serverUrl = (branding.getProperty("serverUrl") ?: "http://127.0.0.1:8080").trim()
val appDisplayName = (branding.getProperty("appName") ?: "tupremium androids").trim()
val applicationIdFromBranding = (branding.getProperty("applicationId") ?: "com.tupremium.androids")
    .trim()
    .lowercase()

android {
    namespace = "com.tupremium.androids"
    compileSdk = 36

    defaultConfig {
        applicationId = applicationIdFromBranding
        minSdk = 26
        targetSdk = 36
        versionCode = 1
        versionName = "1"
        buildConfigField("String", "SERVER_URL", "\"$serverUrl\"")
        resValue("string", "app_name", appDisplayName)
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
}
