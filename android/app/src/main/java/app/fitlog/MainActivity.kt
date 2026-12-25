package app.fitlog

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.TypedValue
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.inputmethod.InputMethodManager
import java.io.File
import java.util.Locale
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import java.lang.ref.WeakReference
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.math.roundToInt

class MainActivity : ComponentActivity() {

    private lateinit var rootLayout: FrameLayout
    private lateinit var webView: WebView
    private lateinit var loadingView: LoadingScreen
    private lateinit var errorScrollView: ScrollView
    private lateinit var errorDetailView: TextView

    private var loadedBaseUrl: String? = null
    private var localPort: Int = 0
    private var pendingFileChooserCallback: ValueCallback<Array<Uri>>? = null
    private var pendingCameraUri: Uri? = null
    private var pendingCameraFile: File? = null
    private var insetTopCssPx: Float = 0f
    private var insetBottomCssPx: Float = 0f
    private var insetsAppliedOnce: Boolean = false
    private val appBgColor: Int = LoadingScreen.BG_COLOR
    /** 点提醒通知要打开的页面（如 /plans）；冷启动时等服务就绪后再跳转。 */
    private var pendingOpenPath: String? = null

    /** 这个 Activity 里网页是否至少完整加载过一次（任务 055：回到前台兜底只在此之后才做）。 */
    private var pageLoadedOnce: Boolean = false
    /** Activity 当前是否处于 resumed（给启动界面判断要不要播淡出动画）。 */
    private var isResumedNow: Boolean = false
    /** 最近一次加载完成的页面的「路径+查询」，只存在内存里，渲染进程被杀重建 WebView 时回到这一页。 */
    private var lastPagePathQuery: String? = null
    private val mainHandler = Handler(Looper.getMainLooper())
    /** 回到前台后的第一次触摸是否已记录（诊断用：用户说「点一下屏幕才出现内容」）。 */
    private var firstTouchLogged: Boolean = false

    /** 去系统设置开「允许安装未知应用」了，回到前台时接着安装（任务 062）。 */
    private var awaitingInstallPermission: Boolean = false
    private val updateListener: (org.json.JSONObject) -> Unit = { s -> onUpdateState(s) }

    private val screenReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            val event = when (intent?.action) {
                Intent.ACTION_SCREEN_ON -> "屏幕亮"
                Intent.ACTION_SCREEN_OFF -> "屏幕灭"
                Intent.ACTION_USER_PRESENT -> "屏幕解锁"
                else -> return
            }
            LifecycleLog.log(applicationContext, event, webViewSnapshot())
        }
    }

    private val openDocumentLauncher = registerForActivityResult(
        ActivityResultContracts.OpenDocument(),
    ) { uri: Uri? ->
        deliverFileChooserResult(uri?.let { arrayOf(it) })
    }

    private val takePictureLauncher = registerForActivityResult(
        ActivityResultContracts.TakePicture(),
    ) { success: Boolean ->
        val uri = pendingCameraUri
        val file = pendingCameraFile
        pendingCameraUri = null
        pendingCameraFile = null
        if (success && uri != null && file != null && file.length() > 0L) {
            deliverFileChooserResult(arrayOf(uri))
        } else {
            runCatching { file?.delete() }
            deliverFileChooserResult(null)
        }
    }

    private val pickVisualMediaLauncher = registerForActivityResult(
        ActivityResultContracts.PickVisualMedia(),
    ) { uri: Uri? ->
        deliverFileChooserResult(uri?.let { arrayOf(it) })
    }

    private val getImageContentLauncher = registerForActivityResult(
        ActivityResultContracts.GetContent(),
    ) { uri: Uri? ->
        deliverFileChooserResult(uri?.let { arrayOf(it) })
    }

    private val requestNotifyLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { _: Boolean ->
        // 问过一次就记下：再被拒绝且系统不再弹框时，才能区分「还没问过」和「只能去设置里开」
        getSharedPreferences(NOTIFY_PREFS, MODE_PRIVATE).edit().putBoolean(KEY_NOTIFY_ASKED, true).apply()
        dispatchNotifyState()
    }

    /**
     * 通知权限状态：granted / default（还没问过）/ denied（拒绝过，还能再问一次）/ blocked（只能去系统设置里开）。
     */
    private fun computeNotifyState(): String {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            if (shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS)) {
                return "denied"
            }
            val asked = getSharedPreferences(NOTIFY_PREFS, MODE_PRIVATE).getBoolean(KEY_NOTIFY_ASKED, false)
            return if (asked) "blocked" else "default"
        }
        val nm = getSystemService(NotificationManager::class.java)
        if (nm == null || !nm.areNotificationsEnabled()) {
            return "blocked"
        }
        val channel = nm.getNotificationChannel(ReminderNotifier.CHANNEL_ID)
        if (channel != null && channel.importance == NotificationManager.IMPORTANCE_NONE) {
            return "blocked"
        }
        return "granted"
    }

    private fun requestNotifyPermission() {
        val state = computeNotifyState()
        if ((state == "default" || state == "denied") && Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            try {
                requestNotifyLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                return
            } catch (_: Exception) {
                // 落到下面，把当前状态回传给网页
            }
        }
        dispatchNotifyState()
    }

    /** 把最新通知状态回传给网页：window 上的 fitlog:notify-state 事件，detail 是状态字符串。 */
    private fun dispatchNotifyState() {
        if (!::webView.isInitialized) {
            return
        }
        val js = "window.dispatchEvent(new CustomEvent('fitlog:notify-state',{detail:'${computeNotifyState()}'}));"
        webView.evaluateJavascript(js, null)
    }

    private fun dispatchEventToWeb(name: String) {
        if (!::webView.isInitialized) {
            return
        }
        webView.evaluateJavascript("window.dispatchEvent(new CustomEvent('$name'));", null)
    }

    private inner class FitlogJsBridge {
        @JavascriptInterface
        fun notifyState(): String = computeNotifyState()

        @JavascriptInterface
        fun requestNotify() {
            runOnUiThread { requestNotifyPermission() }
        }

        @JavascriptInterface
        fun openNotifySettings() {
            runOnUiThread {
                runCatching {
                    startActivity(
                        Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                            .putExtra(Settings.EXTRA_APP_PACKAGE, packageName),
                    )
                }
            }
        }

        @JavascriptInterface
        fun openAppSettings() {
            runOnUiThread {
                runCatching {
                    startActivity(
                        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
                            .setData(Uri.fromParts("package", packageName, null)),
                    )
                }
            }
        }

        @JavascriptInterface
        fun deviceBrand(): String = Build.MANUFACTURER.lowercase(Locale.ROOT)

        /** 上次启动的耗时说明（如「总 3.2s：Python 1.1s · 服务 0.9s · 就绪 0.7s · 首屏 0.5s」）；还没有记录时返回空字符串。 */
        @JavascriptInterface
        fun startupTiming(): String = FitlogServer.lastStartupTiming(applicationContext)

        @JavascriptInterface
        fun syncReminders() {
            ReminderScheduler.syncAsync(applicationContext)
        }

        /**
         * 把诊断信息（版本、系统、机型、上次启动耗时、最近 120 行生命周期记录）复制到系统剪贴板。
         * 不含饮食、体重等个人数据，也没有 token / 密码。成功返回 "ok"，失败返回 "error"。
         */
        @JavascriptInterface
        fun copyDiagnostics(): String {
            val text = LifecycleLog.diagnosticsText(applicationContext)
            var ok = false
            val done = CountDownLatch(1)
            runOnUiThread {
                try {
                    val cm = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("热量账本诊断信息", text))
                    ok = true
                } catch (_: Exception) {
                    ok = false
                } finally {
                    done.countDown()
                }
            }
            done.await(2, TimeUnit.SECONDS)
            return if (ok) "ok" else "error"
        }

        /** APP 内更新（任务 062）：json = {version, url, sha256, size}；返回 "ok" / "busy" / "invalid:原因"。 */
        @JavascriptInterface
        fun startUpdate(json: String): String = AppUpdater.start(applicationContext, localPort, json)

        /** 当前更新状态 JSON：{stage, version, pct?, message}。 */
        @JavascriptInterface
        fun updateStatus(): String = AppUpdater.status()

        /** 已下载好的安装包再调起一次系统安装。 */
        @JavascriptInterface
        fun installUpdate() {
            runOnUiThread { launchUpdateInstall() }
        }

        @JavascriptInterface
        fun exitApp() {
            runOnUiThread { finishAndRemoveTask() }
        }

        @JavascriptInterface
        fun showKeyboard() {
            runOnUiThread {
                if (!::webView.isInitialized || webView.visibility != View.VISIBLE) {
                    return@runOnUiThread
                }
                webView.isFocusable = true
                webView.isFocusableInTouchMode = true
                webView.requestFocus()
                val imm = getSystemService(INPUT_METHOD_SERVICE) as? InputMethodManager
                imm?.showSoftInput(webView, InputMethodManager.SHOW_IMPLICIT)
            }
        }
    }

    private fun onUpdateState(state: org.json.JSONObject) {
        if (::webView.isInitialized) {
            // JSONObject.toString() 的结果本身就是合法的 JS 字面量
            webView.evaluateJavascript(
                "window.dispatchEvent(new CustomEvent('fitlog:update-state',{detail:$state}));",
                null,
            )
        }
        if (state.optString("stage") == "install" && isResumedNow) {
            launchUpdateInstall()
        }
    }

    /** 回到前台：刚从「允许安装未知应用」设置页回来，或下载在后台完成了，就接着安装。 */
    private fun resumeUpdateInstall() {
        if (awaitingInstallPermission) {
            awaitingInstallPermission = false
            if (packageManager.canRequestPackageInstalls()) {
                launchUpdateInstall()
            } else {
                AppUpdater.markReady("没有打开「允许安装应用」，暂时装不了")
            }
            return
        }
        if (org.json.JSONObject(AppUpdater.status()).optString("stage") == "install") {
            launchUpdateInstall()
        }
    }

    /** 调起系统安装界面。第一次需要用户在系统设置里允许本 APP 安装应用。 */
    private fun launchUpdateInstall() {
        val file = AppUpdater.readyFile
        if (file == null || !file.exists()) {
            return
        }
        if (!packageManager.canRequestPackageInstalls()) {
            awaitingInstallPermission = true
            AppUpdater.markReady("请在系统设置里允许「热量账本」安装应用，返回后会继续安装")
            val opened = runCatching {
                startActivity(
                    Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")),
                )
            }.isSuccess
            if (!opened) {
                awaitingInstallPermission = false
                AppUpdater.markReady("打不开系统设置，请手动允许「热量账本」安装应用后再试")
            }
            return
        }
        val ok = runCatching {
            val uri = FileProvider.getUriForFile(this, "${packageName}.fileprovider", file)
            startActivity(
                Intent(Intent.ACTION_VIEW)
                    .setDataAndType(uri, "application/vnd.android.package-archive")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION),
            )
        }.isSuccess
        LifecycleLog.log(applicationContext, "update", if (ok) "已调起系统安装 ${file.name}" else "调起系统安装失败")
        AppUpdater.markReady(if (ok) "在系统弹窗里点「更新」。没装上可以再点一次" else "调起系统安装失败，请重试")
    }

    private fun deliverFileChooserResult(uris: Array<Uri>?) {
        val callback = pendingFileChooserCallback
        pendingFileChooserCallback = null
        callback?.onReceiveValue(uris)
    }

    private fun cleanupLabelCache() {
        val dir = File(cacheDir, "label")
        if (dir.isDirectory) {
            dir.listFiles()?.forEach { f -> runCatching { f.delete() } }
        }
    }

    private fun launchCameraCapture() {
        try {
            cleanupLabelCache()
            val dir = File(cacheDir, "label")
            if (!dir.exists()) {
                dir.mkdirs()
            }
            val photoFile = File(dir, "label_${System.currentTimeMillis()}.jpg")
            val uri = FileProvider.getUriForFile(this, "${packageName}.fileprovider", photoFile)
            pendingCameraFile = photoFile
            pendingCameraUri = uri
            takePictureLauncher.launch(uri)
        } catch (_: Exception) {
            pendingCameraFile = null
            pendingCameraUri = null
            deliverFileChooserResult(null)
        }
    }

    private fun launchImageGallery() {
        try {
            cleanupLabelCache()
            if (ActivityResultContracts.PickVisualMedia.isPhotoPickerAvailable(this)) {
                pickVisualMediaLauncher.launch(
                    PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly),
                )
            } else {
                getImageContentLauncher.launch("image/*")
            }
        } catch (_: Exception) {
            deliverFileChooserResult(null)
        }
    }

    private fun showImageSourceChooser() {
        var handled = false
        try {
            AlertDialog.Builder(this)
                .setTitle("选择图片")
                .setItems(arrayOf("拍照", "从相册选")) { _, which ->
                    handled = true
                    if (which == 0) {
                        launchCameraCapture()
                    } else {
                        launchImageGallery()
                    }
                }
                .setNegativeButton("取消") { dialog, _ ->
                    dialog.cancel()
                }
                .setOnCancelListener {
                    if (!handled) {
                        handled = true
                        deliverFileChooserResult(null)
                    }
                }
                .setOnDismissListener {
                    if (!handled) {
                        handled = true
                        deliverFileChooserResult(null)
                    }
                }
                .show()
        } catch (_: Exception) {
            if (!handled) {
                deliverFileChooserResult(null)
            }
        }
    }

    private val serverListener: (FitlogServer.State) -> Unit = { state ->
        renderState(state)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        LifecycleLog.log(
            applicationContext,
            "onCreate",
            (if (savedInstanceState == null) "首次创建" else "系统重建") + " 服务=" + describeServerState(),
        )

        buildViews()
        loadingView.activityResumed = { isResumedNow }
        // 进程还活着、只是 Activity 重建（服务已经就绪）：启动界面只显示背景色，不闪品牌页
        loadingView.setBrandVisible(FitlogServer.currentState() !is FitlogServer.State.Ready)
        LifecycleLog.log(applicationContext, "loading显示", "初始 brand=${FitlogServer.currentState() !is FitlogServer.State.Ready}")
        setupEdgeToEdge()
        setupWindowInsets()
        setupWebView()
        setupBackHandling()

        ReminderNotifier.ensureChannel(this)
        handleOpenIntent(intent)

        // 屏幕亮灭只写进诊断记录；系统广播，不对外开放
        ContextCompat.registerReceiver(
            this,
            screenReceiver,
            IntentFilter().apply {
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(Intent.ACTION_SCREEN_OFF)
                addAction(Intent.ACTION_USER_PRESENT)
            },
            ContextCompat.RECEIVER_NOT_EXPORTED,
        )

        FitlogServer.addListener(serverListener)
        FitlogServer.ensureStarted(this)

        AppUpdater.cleanup(applicationContext)
        AppUpdater.listener = updateListener
    }

    private fun describeServerState(): String = when (FitlogServer.currentState()) {
        is FitlogServer.State.Idle -> "Idle"
        is FitlogServer.State.Starting -> "Starting"
        is FitlogServer.State.Ready -> "Ready"
        is FitlogServer.State.Failed -> "Failed"
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleOpenIntent(intent)
    }

    /** 点提醒通知：APP 已在运行就直接跳转；冷启动先记下，等服务就绪后经 /__app_auth 的 next 参数进入。 */
    private fun handleOpenIntent(intent: Intent?) {
        val path = intent?.getStringExtra(ReminderNotifier.EXTRA_OPEN_PATH) ?: return
        intent.removeExtra(ReminderNotifier.EXTRA_OPEN_PATH)
        if (!path.startsWith("/") || path.startsWith("//")) {
            return
        }
        val state = FitlogServer.currentState()
        if (loadedBaseUrl != null && localPort > 0 && state is FitlogServer.State.Ready) {
            webView.loadUrl("http://127.0.0.1:$localPort$path")
        } else {
            pendingOpenPath = path
        }
    }

    override fun onStart() {
        super.onStart()
        LifecycleLog.log(applicationContext, "onStart")
        current = WeakReference(this)
    }

    override fun onResume() {
        super.onResume()
        isResumedNow = true
        firstTouchLogged = false
        LifecycleLog.log(
            applicationContext,
            "onResume",
            "服务=${describeServerState()} 页面已加载=$pageLoadedOnce ${webViewSnapshot()}",
        )
        // 从系统设置里回来后，让网页上的通知胶囊跟上最新状态
        dispatchNotifyState()
        if (::webView.isInitialized) {
            webView.onResume()
        }
        refreshWebView("onResume")
        ensureContentVisible("onResume")
        // 过夜后回到前台：让网页比较一下「今天」有没有变（网页自己的 visibilitychange 在 WebView 里不一定可靠；任务 056 A1）
        if (::webView.isInitialized && pageLoadedOnce) {
            webView.evaluateJavascript("window.fitlogCheckDay && window.fitlogCheckDay()", null)
            AutoBackup.maybeRun(applicationContext, localPort)
        }
        AppUpdater.listener = updateListener
        resumeUpdateInstall()
    }

    /** WebView 当前状态的一行描述，写进诊断记录：可见性、宽高、isShown、窗口焦点。 */
    private fun webViewSnapshot(): String {
        if (!::webView.isInitialized) return "web=未创建"
        return "web[vis=${webView.visibility} ${webView.width}x${webView.height} shown=${webView.isShown} focus=${hasWindowFocus()}]"
    }

    /**
     * 强制 WebView 重新出帧（任务 055）。用户看到的纯色是米色，也就是 WebView 自己的背景色：
     * WebView 停止出帧后就只剩这个颜色，点一下触发重绘内容才出来。
     * 服务 Ready 且 WebView 已创建就做，不看启动界面状态，也不看页面是否加载过。
     */
    private fun refreshWebView(source: String) {
        if (!::webView.isInitialized) return
        if (FitlogServer.currentState() !is FitlogServer.State.Ready) return
        val target = webView
        target.onResume()
        target.invalidate()
        target.post { target.invalidate() }
        target.postDelayed({ target.invalidate() }, 300L)
    }

    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        if (!firstTouchLogged && ev.actionMasked == MotionEvent.ACTION_DOWN) {
            firstTouchLogged = true
            LifecycleLog.log(applicationContext, "回前台后首次触摸", webViewSnapshot())
        }
        return super.dispatchTouchEvent(ev)
    }

    override fun onPause() {
        isResumedNow = false
        LifecycleLog.log(applicationContext, "onPause")
        // 只暂停这一个 WebView；不要用 pauseTimers / resumeTimers（它们是全局的，会影响别的 WebView）
        if (::webView.isInitialized) {
            webView.onPause()
        }
        super.onPause()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        LifecycleLog.log(applicationContext, "onWindowFocusChanged", "hasFocus=$hasFocus ${webViewSnapshot()}")
        if (hasFocus) {
            refreshWebView("onWindowFocusChanged")
            ensureContentVisible("onWindowFocusChanged")
        }
    }

    /**
     * 回到前台的兜底（任务 055）：服务已就绪、且网页完整加载过一次，就保证启动界面已隐藏、网页可见，并强制重绘一次。
     * 针对「锁屏一段时间后亮屏，整屏纯色，点一下才出现内容」。
     */
    private fun ensureContentVisible(source: String) {
        if (!pageLoadedOnce || !::webView.isInitialized) return
        if (FitlogServer.currentState() !is FitlogServer.State.Ready) return
        val needFix = loadingView.visibility == View.VISIBLE ||
            webView.visibility != View.VISIBLE ||
            errorScrollView.visibility == View.VISIBLE
        if (needFix) {
            LifecycleLog.log(
                applicationContext,
                "兜底生效",
                "来源=$source loading=${loadingView.visibility} web=${webView.visibility} error=${errorScrollView.visibility}",
            )
        }
        if (loadingView.visibility == View.VISIBLE) {
            loadingView.hideNow("兜底($source)")
        }
        errorScrollView.visibility = View.GONE
        webView.visibility = View.VISIBLE
        webView.invalidate()
        webView.post { webView.invalidate() }
    }

    override fun onStop() {
        LifecycleLog.log(applicationContext, "onStop")
        if (current?.get() === this) {
            current = null
        }
        // 数据只在前台时改变：离开前台时按最新数据重排提醒闹钟
        ReminderScheduler.syncAsync(applicationContext)
        super.onStop()
    }

    override fun onDestroy() {
        LifecycleLog.log(applicationContext, "onDestroy", "finishing=$isFinishing 配置变更=$isChangingConfigurations")
        runCatching { unregisterReceiver(screenReceiver) }
        FitlogServer.removeListener(serverListener)
        if (AppUpdater.listener === updateListener) {
            AppUpdater.listener = null
        }
        deliverFileChooserResult(null)
        cleanupLabelCache()
        webView.stopLoading()
        webView.destroy()
        super.onDestroy()
    }

    private fun handleBackNavigation(): Boolean {
        if (webView.visibility == View.VISIBLE && webView.canGoBack()) {
            webView.goBack()
            return true
        }
        return false
    }

    private fun setupBackHandling() {
        onBackPressedDispatcher.addCallback(
            this,
            object : OnBackPressedCallback(true) {
                override fun handleOnBackPressed() {
                    if (!handleBackNavigation()) {
                        finish()
                    }
                }
            },
        )
    }

    private fun buildViews() {
        rootLayout = FrameLayout(this).apply {
            setBackgroundColor(appBgColor)
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
            )
        }

        webView = createWebView()

        loadingView = LoadingScreen(this)

        val errorContainer = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val pad = dp(16)
            setPadding(pad, pad, pad, pad)
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            )

            addView(TextView(this@MainActivity).apply {
                text = "启动失败"
                setTextColor(Color.parseColor("#B00020"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 20f)
                setTypeface(typeface, Typeface.BOLD)
            })

            addView(TextView(this@MainActivity).apply {
                text = "请将下方错误信息截图发给开发者以便排查："
                setTextColor(Color.parseColor("#555555"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
                setPadding(0, dp(6), 0, dp(12))
            })

            addView(Button(this@MainActivity).apply {
                text = "重试启动"
                setOnClickListener {
                    FitlogServer.ensureStarted(this@MainActivity, forceRetry = true)
                }
            })

            errorDetailView = TextView(this@MainActivity).apply {
                setTextColor(Color.parseColor("#222222"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
                typeface = Typeface.MONOSPACE
                setTextIsSelectable(true)
                setPadding(0, dp(12), 0, dp(24))
            }
            addView(errorDetailView)
        }

        errorScrollView = ScrollView(this).apply {
            visibility = View.GONE
            clipToPadding = false
            setBackgroundColor(appBgColor)
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            )
            addView(errorContainer)
        }

        rootLayout.addView(webView)
        rootLayout.addView(loadingView)
        rootLayout.addView(errorScrollView)
        setContentView(rootLayout)
    }

    private fun createWebView(): WebView =
        WebView(this).apply {
            visibility = View.INVISIBLE
            setBackgroundColor(appBgColor)
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            )
        }

    /**
     * WebView 渲染进程被系统杀掉后（任务 055）：销毁旧 WebView，建一个新的放回原位，
     * 再走一遍 Ready 的加载流程（带上 /__app_auth 的 next，回到出事前那一页）。启动界面先盖住，页面加载完再淡出。
     */
    private fun rebuildWebView(reason: String) {
        LifecycleLog.log(applicationContext, "重建WebView", reason)
        val old = webView
        val index = rootLayout.indexOfChild(old).coerceAtLeast(0)
        rootLayout.removeView(old)
        runCatching {
            old.stopLoading()
            old.destroy()
        }
        pageLoadedOnce = false
        loadedBaseUrl = null
        webView = createWebView()
        rootLayout.addView(webView, index)
        setupWebView()
        if (isResumedNow) {
            webView.onResume()
        }
        val state = FitlogServer.currentState()
        if (state is FitlogServer.State.Ready) {
            loadingView.showAgain(brandVisible = false)
            val back = lastPagePathQuery
            if (back != null && pendingOpenPath == null && back.startsWith("/") && !back.startsWith("//")) {
                pendingOpenPath = back
            }
            renderState(state)
        }
    }

    private fun setupEdgeToEdge() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            window.isStatusBarContrastEnforced = false
            window.isNavigationBarContrastEnforced = false
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.VANILLA_ICE_CREAM) {
                @Suppress("DEPRECATION")
                window.statusBarColor = Color.TRANSPARENT
                @Suppress("DEPRECATION")
                window.navigationBarColor = Color.TRANSPARENT
            }
            val lightBars = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
            window.insetsController?.setSystemBarsAppearance(lightBars, lightBars)
        } else {
            @Suppress("DEPRECATION")
            window.statusBarColor = Color.TRANSPARENT
            @Suppress("DEPRECATION")
            window.navigationBarColor = Color.TRANSPARENT
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                    or View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
                    or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
                )
        }
    }

    private fun setupWindowInsets() {
        rootLayout.setOnApplyWindowInsetsListener { view, insets ->
            val left: Int
            val top: Int
            val right: Int
            val navBottom: Int
            val imeBottom: Int
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                val bars = insets.getInsets(
                    WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout(),
                )
                val ime = insets.getInsets(WindowInsets.Type.ime())
                left = bars.left
                top = bars.top
                right = bars.right
                imeBottom = ime.bottom.coerceAtLeast(0)
                navBottom = if (imeBottom > 0) 0 else bars.bottom.coerceAtLeast(0)
            } else {
                @Suppress("DEPRECATION")
                left = insets.systemWindowInsetLeft
                @Suppress("DEPRECATION")
                top = insets.systemWindowInsetTop
                @Suppress("DEPRECATION")
                right = insets.systemWindowInsetRight
                @Suppress("DEPRECATION")
                val sysBottom = insets.systemWindowInsetBottom.coerceAtLeast(0)
                @Suppress("DEPRECATION")
                val stableBottom = insets.stableInsetBottom.coerceAtLeast(0)
                val keyboardVisible = sysBottom > stableBottom
                imeBottom = if (keyboardVisible) sysBottom else 0
                navBottom = if (keyboardVisible) 0 else sysBottom
            }

            // 根布局保留左右安全区；软键盘弹出时底部垫高 imeBottom 缩小 WebView（等效 adjustResize），收起时为 0
            view.setPadding(left, 0, right, imeBottom)

            // 出错页面是原生 View，自己避开状态栏与导航栏（键盘弹出时 rootLayout 已垫底，不重复叠加）。
            // 启动界面不加内边距：图标圆心要在整个窗口（含状态栏）的正中，和系统启动图对上
            errorScrollView.setPadding(0, top, 0, navBottom)

            val density = resources.displayMetrics.density.coerceAtLeast(1f)
            insetTopCssPx = top / density
            insetBottomCssPx = navBottom / density
            insetsAppliedOnce = true
            applyWebViewInsets()
            insets
        }
        rootLayout.requestApplyInsets()
    }

    private fun applyWebViewInsets() {
        if (!insetsAppliedOnce) {
            return
        }
        val topPx = String.format(Locale.US, "%.2fpx", insetTopCssPx)
        val bottomPx = String.format(Locale.US, "%.2fpx", insetBottomCssPx)
        val js = "document.documentElement.style.setProperty('--app-inset-top','$topPx');" +
            "document.documentElement.style.setProperty('--app-inset-bottom','$bottomPx');"
        webView.evaluateJavascript(js, null)
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, false)

        with(webView.settings) {
            // 首次创建和渲染进程恢复都走这里。保留系统字号，只限制页面文字的最大放大比例。
            textZoom = (resources.configuration.fontScale * 100).roundToInt().coerceAtMost(MAX_WEB_TEXT_ZOOM)
            javaScriptEnabled = true
            domStorageEnabled = true
            useWideViewPort = true
            loadWithOverviewMode = true
            cacheMode = WebSettings.LOAD_DEFAULT
            allowFileAccess = false
            allowContentAccess = false
        }

        webView.addJavascriptInterface(FitlogJsBridge(), "FitlogApp")

        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?,
            ): Boolean {
                if (filePathCallback == null) {
                    return false
                }
                deliverFileChooserResult(null)
                pendingFileChooserCallback = filePathCallback
                val wantsImage = fileChooserParams?.acceptTypes.orEmpty().any { mime ->
                    val normalized = mime.trim().lowercase(Locale.US)
                    normalized == "image/*" || normalized.startsWith("image/")
                }
                if (wantsImage) {
                    showImageSourceChooser()
                    return true
                }
                return try {
                    openDocumentLauncher.launch(arrayOf("*/*"))
                    true
                } catch (_: Exception) {
                    deliverFileChooserResult(null)
                    false
                }
            }
        }
        webView.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            WebDownloader.download(
                context = applicationContext,
                url = url,
                userAgent = userAgent,
                contentDisposition = contentDisposition,
                mimeType = mimeType,
            )
        }
        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest,
            ): Boolean {
                val uri = request.url
                if (isLocalAppUri(uri)) {
                    return false
                }
                openExternally(uri)
                return true
            }

            override fun onPageCommitVisible(view: WebView, url: String?) {
                super.onPageCommitVisible(view, url)
                applyWebViewInsets()
            }

            override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                // 旧 WebView 的迟到回调：已经换掉了，不再处理
                if (view !== webView) {
                    return true
                }
                val crashed = detail.didCrash()
                LifecycleLog.log(
                    applicationContext,
                    "onRenderProcessGone",
                    "didCrash=$crashed priority=${detail.rendererPriorityAtExit()}",
                )
                // 返回 true 表示由我们处理，不让整个 APP 崩溃；换到下一轮消息里重建，避免在回调里销毁自己
                mainHandler.post { rebuildWebView(if (crashed) "渲染进程崩溃" else "渲染进程被系统回收") }
                return true
            }

            override fun onPageFinished(view: WebView, url: String?) {
                super.onPageFinished(view, url)
                // 只记路径，不记查询参数（/__app_auth 的 token 在查询里）
                val parsed = runCatching { Uri.parse(url) }.getOrNull()
                LifecycleLog.log(applicationContext, "onPageFinished", parsed?.path.orEmpty())
                applyWebViewInsets()
                if (FitlogServer.currentState() is FitlogServer.State.Ready) {
                    if (parsed != null && isLocalAppUri(parsed) && parsed.path != "/__app_auth") {
                        lastPagePathQuery = (parsed.encodedPath ?: "/") +
                            (parsed.encodedQuery?.let { "?$it" } ?: "")
                    }
                    pageLoadedOnce = true
                    errorScrollView.visibility = View.GONE
                    webView.visibility = View.VISIBLE
                    // 启动界面 200ms 淡出，网页同时显示
                    loadingView.fadeOut()
                    FitlogServer.reportFirstPage(applicationContext)
                    // 每周自动备份（任务 059 B5）：页面加载过才有登录 cookie
                    AutoBackup.maybeRun(applicationContext, localPort)
                }
            }
        }
    }

    private fun isLocalAppUri(uri: Uri): Boolean {
        val scheme = uri.scheme?.lowercase() ?: return false
        if (scheme != "http" && scheme != "https") {
            return false
        }
        val host = uri.host?.lowercase() ?: return false
        if (host != "127.0.0.1" && host != "localhost") {
            return false
        }
        return localPort <= 0 || uri.port == localPort
    }

    private fun openExternally(uri: Uri) {
        runCatching {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        }
    }

    private fun renderState(state: FitlogServer.State) {
        when (state) {
            is FitlogServer.State.Idle,
            is FitlogServer.State.Starting -> {
                loadingView.showAgain(brandVisible = true)
                errorScrollView.visibility = View.GONE
                webView.visibility = View.INVISIBLE
            }
            is FitlogServer.State.Ready -> {
                localPort = state.port
                val openPath = pendingOpenPath
                pendingOpenPath = null
                if (loadedBaseUrl != state.url) {
                    loadedBaseUrl = state.url
                    val target = if (openPath != null && state.url.endsWith("&next=/")) {
                        state.url.dropLast(1) + Uri.encode(openPath)
                    } else {
                        state.url
                    }
                    webView.loadUrl(target)
                } else {
                    loadingView.fadeOut()
                    errorScrollView.visibility = View.GONE
                    webView.visibility = View.VISIBLE
                    if (openPath != null) {
                        webView.loadUrl("http://127.0.0.1:${state.port}$openPath")
                    }
                }
            }
            is FitlogServer.State.Failed -> {
                loadingView.hideNow()
                webView.visibility = View.GONE
                errorScrollView.visibility = View.VISIBLE
                errorDetailView.text = buildString {
                    append("=== 错误信息 ===\n")
                    append(state.error)
                    append("\n\n=== fitlog.log 最近日志 ===\n")
                    append(state.logTail)
                }
            }
        }
    }

    private fun dp(value: Int): Int =
        TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP,
            value.toFloat(),
            resources.displayMetrics,
        ).toInt()

    companion object {
        private const val MAX_WEB_TEXT_ZOOM = 150
        private const val NOTIFY_PREFS = "fitlog_notify"
        private const val KEY_NOTIFY_ASKED = "asked"

        @Volatile
        private var current: WeakReference<MainActivity>? = null

        /** 通知按钮在后台记录完成后调用：APP 在前台时让网页刷新计划卡和首页计划条。 */
        fun dispatchRemindersChanged() {
            val activity = current?.get() ?: return
            activity.runOnUiThread { activity.dispatchEventToWeb("fitlog:reminders-changed") }
        }
    }
}
