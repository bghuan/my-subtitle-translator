plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.zhmy.dub"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.zhmy.dub"
        minSdk = 29
        targetSdk = 34
        versionCode = 8
        versionName = "1.7"
        // 只留真机的两种 ABI，x86 模拟器用的那套不用打进去（省 ~23MB）
        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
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
    // 只要这一个：中文 OCR bundled 版，模型塞在 APK 里，不联网、不依赖 Play 服务在线下载
    implementation("com.google.mlkit:text-recognition-chinese:16.0.1")
}

// 本机离线构建：ML Kit 想要的 androidx 版本没进缓存，统一钉到缓存里已有的版本
configurations.all {
    resolutionStrategy {
        force(
            "androidx.appcompat:appcompat:1.7.0",
            "androidx.appcompat:appcompat-resources:1.7.0",
            "androidx.activity:activity:1.8.0",
            "androidx.drawerlayout:drawerlayout:1.1.1",
            "androidx.customview:customview:1.1.0",
            "androidx.core:core:1.15.0",
            "androidx.fragment:fragment:1.5.4",
            "androidx.lifecycle:lifecycle-runtime:2.6.2",
            "androidx.lifecycle:lifecycle-viewmodel:2.6.2",
            "androidx.lifecycle:lifecycle-livedata-core:2.6.2",
            "androidx.savedstate:savedstate:1.2.1",
            "androidx.emoji2:emoji2:1.3.0",
            "androidx.viewpager2:viewpager2:1.0.0",
            "androidx.transition:transition:1.5.0"
        )
    }
}

