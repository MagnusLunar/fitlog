# 热量账本（fitlog）Android 外壳

基于 **Chaquopy** 将纯 Python 版 fitlog 打包进安卓 APK：APP 启动时在手机本机 `127.0.0.1` 上运行内置服务，由全屏 `WebView` 加载页面，SQLite 数据库与日志保存在 APP 私有目录（`files/data/`）。

当前仅打包 `arm64-v8a` 架构，最低支持 **Android 10（`minSdk = 29`）**。

## 构建环境要求

- **JDK**：JDK 17+（可以用 Android Studio 自带的 JBR：`C:\Program Files\Android\Android Studio\jbr`）
- **Android SDK**：`platforms;android-37.0`、`build-tools;36.0.0`（`minSdk = 29`、`targetSdk = 37`）
- **桌面端 Python 3.13**：供 Chaquopy 构建阶段解析与编译 Python 依赖（默认由 Chaquopy 自动查找，Windows 上是 `py -3.13`；也可以用环境变量 `FITLOG_BUILD_PYTHON` 指定）
- **Gradle Wrapper**：已随仓库提交（Gradle 9.6.0，AGP 9.5.1，Chaquopy 17.2.0）

## 构建 Debug APK

1. 在 `android/local.properties` 中设置 Android SDK 路径（或设置环境变量 `ANDROID_HOME`）：
   ```properties
   sdk.dir=C\:\\Users\\<用户名>\\AppData\\Local\\Android\\Sdk
   ```
2. 设置 `JAVA_HOME` 并在仓库根目录运行 Gradle Wrapper（PowerShell 示例）：
   ```powershell
   $env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
   .\android\gradlew.bat -p android assembleDebug
   ```
   如果 Chaquopy 找不到桌面端 Python 3.13，可先设置：
   ```powershell
   $env:FITLOG_BUILD_PYTHON = "C:\path\to\python3.13.exe"
   ```

## 正式签名与构建 Release APK

安卓要求同一签名的安装包才能覆盖升级。正式使用前请自己生成一份固定的签名钥匙，并把钥匙文件和密码妥善备份到安全的地方（**一旦丢失，以后将无法为已安装的 APP 出覆盖升级包**）。

1. **生成签名钥匙**（交互式输入密码，脚本不会保存或写死密码）：
   ```powershell
   .\android\make-release-key.ps1
   ```
   脚本会调用 Android Studio 自带 JBR 的 `keytool` 生成 `android/fitlog-release.jks`（RSA 4096，有效期 10000 天，别名 `fitlog`）。

2. **创建签名配置文件** `android/keystore.properties`（已被 `.gitignore` 忽略，切勿提交到 Git）：
   ```properties
   storeFile=fitlog-release.jks
   storePassword=你刚才设置的密钥库密码
   keyAlias=fitlog
   keyPassword=你刚才设置的密钥密码
   ```

3. **构建正式版 Release APK**：
   ```powershell
   $env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
   .\android\gradlew.bat -p android assembleRelease
   ```
   如果没有 `android/keystore.properties`，`assembleRelease` 会直接停止并提示先生成签名钥匙；`assembleDebug` 不受影响。

## 构建产物

APK 输出位置（均已忽略，不提交到 Git）：

- Debug APK：`android/app/build/outputs/apk/debug/app-debug.apk`
- Release APK：`android/app/build/outputs/apk/release/app-release.apk`
