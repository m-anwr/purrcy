import org.gradle.api.tasks.Exec

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.serialization)
    alias(libs.plugins.ksp)
}

android {
    namespace = "ai.purrcy.companion"
    compileSdk = 36

    defaultConfig {
        applicationId = "ai.purrcy.companion"
        minSdk = 26
        targetSdk = 35
        versionCode = 5
        versionName = providers.gradleProperty("purrcyVersionName")
            .orElse(providers.environmentVariable("PURRCY_VERSION_NAME"))
            .orElse("0.1.0")
            .get()

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    val releaseKeystorePath = providers.environmentVariable("ANDROID_KEYSTORE_PATH")
        .orElse(providers.gradleProperty("androidKeystorePath"))
        .orNull
        ?.trim()
        ?.takeIf { it.isNotEmpty() }

    signingConfigs {
        if (releaseKeystorePath != null) {
            create("release") {
                storeFile = file(releaseKeystorePath)
                storePassword = providers.environmentVariable("ANDROID_KEYSTORE_PASSWORD")
                    .orElse(providers.gradleProperty("androidKeystorePassword"))
                    .get()
                keyAlias = providers.environmentVariable("ANDROID_KEY_ALIAS")
                    .orElse(providers.gradleProperty("androidKeyAlias"))
                    .get()
                keyPassword = providers.environmentVariable("ANDROID_KEY_PASSWORD")
                    .orElse(providers.gradleProperty("androidKeyPassword"))
                    .get()
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    androidResources {
        // Default AAPT2 ignoreAssetsPattern skips directories starting with '_' (including Nuxt's `_nuxt/`).
        ignoreAssetsPattern = "!.svn:!.git:!.ds_store:!*.scc:.*:!CVS:!thumbs.db:!picasa.ini:!*~"
    }

    testOptions {
        unitTests.all {
            it.systemProperty(
                "purrcy.sharedDir",
                rootProject.projectDir.resolve("../shared").canonicalPath,
            )
        }
    }
}

tasks.register<Exec>("syncWebAssets") {
    group = "build"
    description = "Runs `nuxt generate` in web-client/ and copies .output/public/ into android/app/src/main/assets/web/."
    workingDir = rootProject.projectDir.parentFile
    commandLine("bash", "scripts/sync-android-web-assets.sh")
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.appcompat)
    implementation(libs.androidx.activity.ktx)
    implementation(libs.androidx.webkit)
    implementation(libs.androidx.browser)
    implementation(libs.androidx.room.runtime)
    implementation(libs.androidx.room.ktx)
    ksp(libs.androidx.room.compiler)

    implementation(libs.kotlinx.coroutines.core)
    implementation(libs.kotlinx.coroutines.android)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.okhttp)

    implementation(libs.androidx.camera.core)
    implementation(libs.androidx.camera.camera2)
    implementation(libs.androidx.camera.lifecycle)
    implementation(libs.androidx.camera.view)
    implementation(libs.zxing.core)

    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.okhttp.mockwebserver)

    androidTestImplementation(libs.androidx.test.ext.junit)
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(libs.androidx.test.runner)
}
