import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.attribute.PosixFilePermission
import java.util.Properties

plugins {
    id("com.android.application")
}

// This computer's own details, never in git: cerys.address (what the app opens) and cerys.signing (the key's settings file).
fun props(file: File) = Properties().apply { if (file.exists()) file.inputStream().use { load(it) } }
val local = props(rootProject.file("local.properties"))
val signingFile = File(local.getProperty("cerys.signing") ?: "/nonexistent")
if (signingFile.exists()) {
    if (Files.isSymbolicLink(signingFile.toPath())) throw GradleException("the signing properties must not be a symlink: $signingFile")
    val perms = Files.getPosixFilePermissions(signingFile.toPath())
    val private = setOf(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE)
    if (!private.containsAll(perms)) throw GradleException("$signingFile can be read or changed by others; run: chmod 600 $signingFile")
}
val signing = props(signingFile)
fun text(s: String) = "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"") + "\""

android {
    namespace = "app.cerys"
    compileSdk = 37

    defaultConfig {
        applicationId = "app.cerys"
        minSdk = 26
        targetSdk = 36
        versionCode = 3
        versionName = "0.3"
    }

    signingConfigs {
        if (signing.containsKey("storeFile")) create("own") {
            storeFile = file(signing.getProperty("storeFile"))
            storePassword = signing.getProperty("storePassword")
            keyAlias = signing.getProperty("keyAlias")
            keyPassword = signing.getProperty("keyPassword") ?: signing.getProperty("storePassword")
        }
    }
    // Refuse a release build without the owner's signing key (an unsigned release is not installable over an old one).
    gradle.taskGraph.whenReady {
        if (allTasks.any { it.name.contains("Release") && !it.name.contains("Test") } && signingConfigs.findByName("own") == null) {
            throw GradleException("release signing isn't configured: set cerys.signing in local.properties to an owner-only signing.properties (chmod 600)")
        }
    }

    buildTypes {
        // The real one: https only, can't be debugged, so nothing on a USB cable can read the token out of it.
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("own")
            buildConfigField("String", "ADDRESS", text(local.getProperty("cerys.address") ?: ""))
        }
        // For the emulator and a throwaway brain only. A different app id, so it never touches the real one's data.
        debug {
            applicationIdSuffix = ".test"
            buildConfigField("String", "ADDRESS", text(""))
        }
    }

    buildFeatures { buildConfig = true }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    // Leaves out the encrypted list of dependencies that is otherwise put in the APK for Google Play.
    dependenciesInfo {
        includeInApk = false
        includeInBundle = false
    }
}

// Her icon is the web app's, copied at build time, so there is one picture to change.
abstract class IconTask : DefaultTask() {
    @get:InputFile abstract val from: RegularFileProperty
    @get:OutputDirectory abstract val out: DirectoryProperty

    @TaskAction fun run() {
        val dir = out.get().dir("drawable-nodpi").asFile.apply { mkdirs() }
        from.get().asFile.copyTo(File(dir, "cerys_core.png"), overwrite = true)
    }
}
val icon = tasks.register<IconTask>("copyIcon") { from.set(rootProject.file("../web/icons/android-foreground.png")) }
androidComponents.onVariants { it.sources.res?.addGeneratedSourceDirectory(icon, IconTask::out) }

dependencies {
    implementation("androidx.core:core:1.20.0")
    implementation("androidx.webkit:webkit:1.18.0")
}
