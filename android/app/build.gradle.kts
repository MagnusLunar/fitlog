import java.util.Properties

plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

// 版本名只有一个来源：app/__init__.py 的 __version__（构建时用正则读出，不要在这里手写）
val appVersionName: String = Regex("""__version__\s*=\s*["']([^"']+)["']""")
    .find(rootProject.file("../app/__init__.py").readText())
    ?.groupValues?.get(1)
    ?: throw GradleException("读不到 app/__init__.py 里的 __version__")

// 不设 FITLOG_BUILD_PYTHON 时由 Chaquopy 自己找 Python 3.13（Windows 上是 py -3.13）
val buildPythonPath: String? = providers.environmentVariable("FITLOG_BUILD_PYTHON").orNull

val keystorePropertiesFile = rootProject.file("keystore.properties")
val keystoreProperties = Properties()
val hasReleaseKeystore = keystorePropertiesFile.isFile
if (hasReleaseKeystore) {
    keystorePropertiesFile.inputStream().use { keystoreProperties.load(it) }
}
val releaseStoreFile = keystoreProperties.getProperty("storeFile")?.trim().orEmpty()
val releaseStorePassword = keystoreProperties.getProperty("storePassword")?.trim().orEmpty()
val releaseKeyAlias = keystoreProperties.getProperty("keyAlias")?.trim().orEmpty()
val releaseKeyPassword = keystoreProperties.getProperty("keyPassword")?.trim().orEmpty()
val releaseSigningComplete = hasReleaseKeystore &&
    releaseStoreFile.isNotEmpty() &&
    releaseStorePassword.isNotEmpty() &&
    releaseKeyAlias.isNotEmpty() &&
    releaseKeyPassword.isNotEmpty()

android {
    namespace = "app.fitlog"
    compileSdk = 37

    defaultConfig {
        applicationId = "app.fitlog"
        minSdk = 29
        targetSdk = 37
        versionCode = 14
        versionName = appVersionName

        ndk {
            abiFilters += "arm64-v8a"
        }
    }

    if (releaseSigningComplete) {
        signingConfigs {
            create("release") {
                storeFile = rootProject.file(releaseStoreFile)
                storePassword = releaseStorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (releaseSigningComplete) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("androidx.activity:activity:1.10.1")
}

val verifyReleaseKeystore = tasks.register("verifyReleaseKeystore") {
    doFirst {
        if (!keystorePropertiesFile.isFile) {
            throw GradleException("请先按 android/README.md 生成签名钥匙（未找到 android/keystore.properties）")
        }
        val required = listOf("storeFile", "storePassword", "keyAlias", "keyPassword")
        val missing = required.filter { keystoreProperties.getProperty(it).isNullOrBlank() }
        if (missing.isNotEmpty()) {
            throw GradleException(
                "请先按 android/README.md 生成签名钥匙（android/keystore.properties 缺少字段：${missing.joinToString(", ")}）",
            )
        }
        val jksFile = rootProject.file(releaseStoreFile)
        if (!jksFile.isFile) {
            throw GradleException("请先按 android/README.md 生成签名钥匙（未找到签名钥匙文件：$releaseStoreFile）")
        }
    }
}

tasks.configureEach {
    if (name == "preReleaseBuild" || name == "assembleRelease" || name == "bundleRelease") {
        dependsOn(verifyReleaseKeystore)
    }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        buildPythonPath?.let { buildPython(it) }

        // migrations 需要作为磁盘上的 .py 文件被 Alembic 扫描加载
        extractPackages("migrations")

        pip {
            install("starlette==1.10.0")
            install("uvicorn==0.54.0")
            install("sqlalchemy==2.0.57")
            install("alembic==1.20.1")
            install("jinja2==3.1.6")
            install("python-multipart==0.0.33")
            install("itsdangerous==2.2.0")
            install("httpx==0.28.1")
            install("markdown-it-py==4.3.0")
            install("openpyxl==3.1.5")
            install("tzdata==2026.6")
        }
    }

    sourceSets {
        getByName("main") {
            // 直接引用仓库根目录中的 app/ 与 migrations/，不复制代码到 android/
            setSrcDirs(listOf("../.."))
            include("app/**", "migrations/**")
            exclude(
                "**/__pycache__/**",
                "**/*.pyc",
                "**/*.pyo",
                "**/*.db",
                "**/*.db-*",
                "**/*.sqlite*",
                "**/.DS_Store",
            )
        }
    }
}
