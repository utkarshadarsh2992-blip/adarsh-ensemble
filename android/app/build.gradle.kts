
import java.net.URI
import java.security.MessageDigest

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
    id("com.google.protobuf")
}

val repoRoot = rootDir.parentFile
val engineDir = layout.buildDirectory.dir("generated/engine")
val uiDir = layout.buildDirectory.dir("generated/ui")
val referenceDir = layout.buildDirectory.dir("generated/appReference")

android {
    namespace = "app.adarsh.ensemble"
    compileSdk = 34
    ndkVersion = "27.2.12479018"

    defaultConfig {
        applicationId = "app.adarsh.ensemble"
        minSdk = 28  // v3 key-rotation signing needs Android 9+; the legacy key is retired
        targetSdk = 34

        // GitHub run number; release metadata and the APK must agree exactly.
        val ciRun = System.getenv("GITHUB_RUN_NUMBER")?.toIntOrNull() ?: 1
        versionCode = ciRun
        versionName = "1.0.$ciRun"

        ndk {
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
        externalNativeBuild {
            cmake {
                arguments += "-DCMAKE_BUILD_TYPE=Release"
                arguments += "-DBUILD_SHARED_LIBS=ON"
                arguments += "-DLLAMA_BUILD_COMMON=OFF"
                arguments += "-DLLAMA_BUILD_EXAMPLES=OFF"
                arguments += "-DLLAMA_BUILD_TESTS=OFF"
                arguments += "-DLLAMA_BUILD_TOOLS=OFF"
                arguments += "-DLLAMA_OPENSSL=OFF"
                arguments += "-DLLAMA_CURL=OFF"
                arguments += "-DGGML_NATIVE=OFF"
                arguments += "-DGGML_OPENMP=OFF"
                arguments += "-DGGML_LLAMAFILE=OFF"
            }
        }
    }

    lint {
        // CI builds assembleRelease; lintVital would otherwise gate the build on unrelated lint findings.
        checkReleaseBuilds = false
    }
    buildTypes {
        release {
            isMinifyEnabled = false
            isDebuggable = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    sourceSets["main"].assets.srcDir(uiDir)
    sourceSets["main"].assets.srcDir(referenceDir)

    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }
}

chaquopy {
    defaultConfig {
        version = "3.12"

        pip {
            install("httpx==0.28.1")
            install("python-dotenv==1.2.4")
            // Verified Chaquopy cp312 Android arm64/x86_64 wheels; needed by KQE's image checks.
            install("Pillow==11.0.0")
        }
    }

    sourceSets {
        getByName("main") {
            srcDir(engineDir)
        }
    }
}

protobuf {
    protoc { artifact = "com.google.protobuf:protoc:3.25.5" }
    plugins {
        create("grpc") { artifact = "io.grpc:protoc-gen-grpc-java:1.67.1" }
    }
    generateProtoTasks {
        all().configureEach {
            builtins { create("java") { option("lite") } }
            plugins { create("grpc") { option("lite") } }
        }
    }
}

// Offline neural voice runtime (sherpa-onnx, static onnxruntime; arm64 + x86_64 used). Downloaded once, not kept in git.
val sherpaVersion = "1.12.40"
val sherpaAar = file("libs/sherpa-onnx-$sherpaVersion.aar")
val sherpaSha256 = "f6c225258b8528ab7537ff92fbb452df4c68d31632c19f45c8ddb9b56eea238d"
fun sha256File(file: File): String {
    val digest = MessageDigest.getInstance("SHA-256")
    file.inputStream().use { input ->
        val buffer = ByteArray(64 * 1024)
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            digest.update(buffer, 0, count)
        }
    }
    return digest.digest().joinToString("") { "%02x".format(it.toInt() and 0xff) }
}
if (!sherpaAar.exists() || sherpaAar.length() < 1_000_000 || sha256File(sherpaAar) != sherpaSha256) {
    if (sherpaAar.exists()) sherpaAar.delete()
    sherpaAar.parentFile.mkdirs()
    val tmp = File(sherpaAar.path + ".part")
    val url = "https://github.com/k2-fsa/sherpa-onnx/releases/download/v$sherpaVersion/sherpa-onnx-static-link-onnxruntime-$sherpaVersion.aar"
    URI(url).toURL().openStream().use { i -> tmp.outputStream().use { o -> i.copyTo(o) } }
    if (!tmp.renameTo(sherpaAar)) throw GradleException("Could not install downloaded sherpa-onnx AAR")
}
if (sha256File(sherpaAar) != sherpaSha256) {
    sherpaAar.delete()
    throw GradleException("sherpa-onnx AAR SHA-256 mismatch")
}

dependencies {
    implementation(platform("com.google.firebase:firebase-bom:34.19.0"))
    implementation("com.google.firebase:firebase-messaging")
    implementation(files(sherpaAar))
    implementation("io.grpc:grpc-okhttp:1.67.1")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")   // Adarsh Live WebSocket
    implementation("io.grpc:grpc-protobuf-lite:1.67.1")
    implementation("io.grpc:grpc-stub:1.67.1")
    implementation("com.google.protobuf:protobuf-javalite:3.25.5")
    compileOnly("javax.annotation:javax.annotation-api:1.3.2")
    implementation("org.apache.commons:commons-compress:1.26.2")
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.webkit:webkit:1.11.0")
    implementation("androidx.camera:camera-camera2:1.3.4")
    implementation("androidx.camera:camera-lifecycle:1.3.4")
    implementation("androidx.camera:camera-view:1.3.4")
    implementation("androidx.security:security-crypto:1.1.0-alpha06")
}

val syncEngine = tasks.register<Copy>("syncEngine") {
    from(repoRoot) {
        include("*.py")
        include("voice_v6/**/*.py")   // V6 voice layer (package)
        include("actions/**/*.py")    // Standard-mode action parser (local rules, no model)
        include("agent_skill_assets/**") // User-provided read-only skills, references and KQE resources.
        exclude("main.py")
    }
    into(engineDir)
}

val syncUi = tasks.register<Copy>("syncUi") {
    from(File(repoRoot, "ui/dist/adarsh.html")) {
        rename { "index.html" }
    }
    into(uiDir)

    doFirst {
        if (!File(repoRoot, "ui/dist/adarsh.html").exists()) {
            throw GradleException(
                "ui/dist/adarsh.html missing. Run: python3 ui/build.py"
            )
        }
    }
}

val referenceAsset = File(referenceDir.get().asFile, "offline-app-reference.json")
val reviewReferenceAsset = File(referenceDir.get().asFile, "app-source-review-reference.json")
val syncAppReference = tasks.register<Exec>("syncAppReference") {
    val builder = File(repoRoot, "scripts/build_offline_reference.py")
    inputs.file(builder)
    inputs.files(fileTree(repoRoot) {
        // Match the review builder's source suffixes, including Controller, tests,
        // config and SecureKeys implementations. The builder remains the policy
        // authority: actual stores/secrets/runtime/vendor are never packaged.
        include("**/*.py", "**/*.kt", "**/*.java", "**/*.js", "**/*.jsx")
        include("**/*.ts", "**/*.tsx", "**/*.css", "**/*.html", "**/*.xml")
        include("**/*.cpp", "**/*.cc", "**/*.c", "**/*.h", "**/*.hpp")
        include("**/*.kts", "**/*.gradle", "**/*.sql", "**/*.sh")
        include("docs/OPEN_MODELS.md", "docs/OFFLINE_SOURCE_ACCESS.md", "docs/QWEN_PRIMARY.md")
        exclude("**/.env*", "**/.git/**", "**/build/**", "**/generated/**", "**/assets/**")
        exclude("**/node_modules/**", "**/vendor/**", "**/dist/**", "**/.gradle/**", "**/.cxx/**")
        exclude("**/libs/**", "**/third_party/**", "**/third-party/**", "**/coverage/**")
    })
    outputs.file(referenceAsset)
    outputs.file(reviewReferenceAsset)
    doFirst { referenceAsset.parentFile.mkdirs() }
    commandLine(
        "python3", builder.absolutePath,
        "--root", repoRoot.absolutePath,
        "--output", referenceAsset.absolutePath,
        "--review-output", reviewReferenceAsset.absolutePath,
    )
}

tasks.named("preBuild") {
    dependsOn(syncEngine, syncUi, syncAppReference)
}

tasks.matching {
    it.name.endsWith("PythonSources")
}.configureEach {
    dependsOn(syncEngine)
}

tasks.matching {
    it.name.startsWith("merge") && it.name.endsWith("Assets")
}.configureEach {
    dependsOn(syncUi, syncAppReference)
}
