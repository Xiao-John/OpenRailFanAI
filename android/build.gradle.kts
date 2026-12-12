// Main Android 使用 Kotlin 和 Jetpack Compose。
plugins {
    id("com.android.application") version "8.10.1" apply false
    id("com.chaquo.python") version "17.0.0" apply false
    id("org.jetbrains.kotlin.android") version "2.2.21" apply false
    id("org.jetbrains.kotlin.plugin.compose") version "2.2.21" apply false
}

// A user init script can add project mirrors, which shadow the repositories
// in settings.gradle.kts. The offline cache is keyed by repository URL, so
// include already downloaded Google/Maven Central artifacts in that case.
if (gradle.startParameter.isOffline) {
    allprojects {
        if (repositories.isNotEmpty()) {
            repositories { google(); mavenCentral() }
        }
    }
}
