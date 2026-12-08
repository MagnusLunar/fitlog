package app.fitlog

import android.content.Context
import android.os.Build
import android.util.Log
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

/**
 * 生命周期诊断记录（任务 055）：最近 120 行，存在 filesDir/data/logs/lifecycle.log，进程重启后还在。
 *
 * 用来排查「锁屏一段时间后亮屏，整屏纯色」这类现象：Activity / 窗口焦点 / 屏幕亮灭 / 页面加载完成 /
 * 启动界面显示与淡出 / WebView 渲染进程被杀 都在这里留一行。
 *
 * 每行格式：`MM-dd HH:mm:ss.SSS 事件 详情`。
 * 隐私：页面只记路径（不记查询参数）；不记饮食、体重等任何个人数据，也不记 token。
 */
object LifecycleLog {

    private const val TAG = "FitlogLifecycle"
    private const val MAX_LINES = 120

    private val lock = Any()
    private val lines = ArrayDeque<String>()
    private var loaded = false
    private val format = SimpleDateFormat("MM-dd HH:mm:ss.SSS", Locale.US)
    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "fitlog-lifecycle-log").apply { isDaemon = true }
    }

    private fun logFile(context: Context): File =
        File(File(PythonRuntime.dataDir(context), "logs").apply { mkdirs() }, "lifecycle.log")

    private fun ensureLoaded(context: Context) {
        if (loaded) return
        loaded = true
        runCatching {
            val file = logFile(context)
            if (file.isFile) {
                file.readLines(Charsets.UTF_8).takeLast(MAX_LINES).forEach { lines.addLast(it) }
            }
        }
    }

    /** 记一行。可以在任何线程调用；写文件在后台线程。 */
    fun log(context: Context, event: String, detail: String = "") {
        val app = context.applicationContext
        val text = synchronized(lock) {
            ensureLoaded(app)
            val stamp = format.format(Date())
            val line = if (detail.isEmpty()) "$stamp $event" else "$stamp $event $detail"
            lines.addLast(line)
            while (lines.size > MAX_LINES) {
                lines.removeFirst()
            }
            line
        }
        Log.d(TAG, text)
        executor.execute { persist(app) }
    }

    private fun persist(context: Context) {
        val snapshot = synchronized(lock) { lines.toList() }
        runCatching { logFile(context).writeText(snapshot.joinToString("\n") + "\n", Charsets.UTF_8) }
    }

    fun recentLines(context: Context): List<String> = synchronized(lock) {
        ensureLoaded(context.applicationContext)
        lines.toList()
    }

    /** 「设置 → 通用 → 关于 → 诊断信息」复制到剪贴板的内容：版本、系统、机型、上次启动耗时、最近记录。 */
    fun diagnosticsText(context: Context): String {
        val app = context.applicationContext
        val info = runCatching { app.packageManager.getPackageInfo(app.packageName, 0) }.getOrNull()
        val versionName = info?.versionName ?: "?"
        val versionCode = if (info != null) info.longVersionCode.toString() else "?"
        val startup = FitlogServer.lastStartupTiming(app).ifEmpty { "无记录" }
        val recent = recentLines(app)
        return buildString {
            append("热量账本 ").append(versionName).append("（versionCode ").append(versionCode).append("）\n")
            append("Android ").append(Build.VERSION.RELEASE).append("（API ").append(Build.VERSION.SDK_INT).append("）\n")
            append("设备：").append(Build.MANUFACTURER).append(' ').append(Build.MODEL).append('\n')
            append("上次启动：").append(startup).append('\n')
            append("--- 最近 ").append(recent.size).append(" 行记录 ---\n")
            recent.forEach { append(it).append('\n') }
        }
    }
}
