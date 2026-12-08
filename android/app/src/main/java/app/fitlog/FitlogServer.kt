package app.fitlog

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import com.chaquo.python.Kwarg
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import java.io.File
import java.io.PrintWriter
import java.io.StringWriter
import java.security.SecureRandom
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.Executors

/**
 * 进程级单例：负责启动并持有内置 Python (fitlog) HTTP 服务。
 * 切后台、旋转屏幕或 Activity 重建时不会重复启动。
 */
object FitlogServer {

    sealed interface State {
        data object Idle : State
        data object Starting : State
        data class Ready(val url: String, val port: Int) : State
        data class Failed(val error: String, val logTail: String) : State
    }

    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "fitlog-bootstrap").apply { isDaemon = true }
    }
    private val mainHandler = Handler(Looper.getMainLooper())
    private val lock = Any()

    @Volatile
    private var state: State = State.Idle
    @Volatile
    private var appToken: String? = null

    /** 一次启动各阶段的耗时（毫秒）；首屏那一项等 MainActivity 回报后才补上。 */
    private class Timing(
        val startAt: Long,
        val pythonMs: Long,
        val serverMs: Long,
        val readyMs: Long,
        val readyAt: Long,
        val pythonWasRunning: Boolean,
    )

    @Volatile
    private var pendingTiming: Timing? = null
    private val listeners = linkedSetOf<(State) -> Unit>()

    private const val PREFS = "fitlog_startup"
    private const val KEY_TIMING = "last_timing"

    fun currentState(): State = state

    fun addListener(listener: (State) -> Unit) {
        val snapshot: State
        synchronized(lock) {
            listeners.add(listener)
            snapshot = state
        }
        mainHandler.post { listener(snapshot) }
    }

    fun removeListener(listener: (State) -> Unit) {
        synchronized(lock) {
            listeners.remove(listener)
        }
    }

    fun ensureStarted(context: Context, forceRetry: Boolean = false) {
        val appContext = context.applicationContext
        synchronized(lock) {
            when (state) {
                is State.Ready, is State.Starting -> return
                is State.Failed -> if (!forceRetry) return
                is State.Idle -> Unit
            }
            state = State.Starting
        }
        notifyListeners(State.Starting)
        val startAt = SystemClock.elapsedRealtime()

        executor.execute {
            val dataDir = File(appContext.filesDir, "data").apply { mkdirs() }
            var entryModule: PyObject? = null
            try {
                // 和提醒接收器共用同一把锁，避免并发初始化 Python
                val pythonWasRunning = Python.isStarted()
                PythonRuntime.ensureStarted(appContext)
                val pythonDoneAt = SystemClock.elapsedRealtime()
                val py = Python.getInstance()
                entryModule = py.getModule("app.android_entry")
                val tzId = TimeZone.getDefault().id
                val token = getOrCreateToken()
                val port = entryModule.callAttr(
                    "start_server",
                    dataDir.absolutePath,
                    tzId,
                    Kwarg("token", token),
                ).toInt()
                val serverDoneAt = SystemClock.elapsedRealtime()
                val ready = entryModule.callAttr("wait_ready", port, 30.0).toBoolean()
                val readyAt = SystemClock.elapsedRealtime()
                if (!ready) {
                    val lastErr = runCatching {
                        entryModule.callAttr("get_last_error").toString()
                    }.getOrDefault("")
                    val msg = buildString {
                        append("本地服务在 30 秒内未就绪（端口 $port）。")
                        if (lastErr.isNotBlank()) {
                            append("\n\n")
                            append(lastErr)
                        }
                    }
                    publishFailure(msg, readLogTail(entryModule, dataDir))
                    return@execute
                }
                val authUrl = "http://127.0.0.1:$port/__app_auth?t=$token&next=/"
                pendingTiming = Timing(
                    startAt = startAt,
                    pythonMs = pythonDoneAt - startAt,
                    serverMs = serverDoneAt - pythonDoneAt,
                    readyMs = readyAt - serverDoneAt,
                    readyAt = readyAt,
                    pythonWasRunning = pythonWasRunning,
                )
                publishState(State.Ready(url = authUrl, port = port))
                // 服务就绪：按最新数据重新排提醒闹钟（内部另开线程，不阻塞这里）
                ReminderScheduler.syncAsync(appContext)
            } catch (t: Throwable) {
                val sw = StringWriter()
                t.printStackTrace(PrintWriter(sw))
                val pyLastErr = runCatching {
                    entryModule?.callAttr("get_last_error")?.toString().orEmpty()
                }.getOrDefault("")
                val msg = buildString {
                    append(t.message ?: t.javaClass.simpleName)
                    if (pyLastErr.isNotBlank()) {
                        append("\n\n--- Python 服务异常 ---\n")
                        append(pyLastErr)
                    }
                    append("\n\n--- 调用栈 ---\n")
                    append(sw.toString())
                }
                publishFailure(msg, readLogTail(entryModule, dataDir))
            }
        }
    }

    /**
     * 首屏（onPageFinished）出来后由 MainActivity 回报，每次启动只记一次：
     * 写一行到 fitlog.log，并把最近一次的结果存进 SharedPreferences，供设置 → 通用 → 关于显示。
     */
    fun reportFirstPage(context: Context) {
        val timing = pendingTiming ?: return
        pendingTiming = null
        val now = SystemClock.elapsedRealtime()
        val text = formatTiming(timing, now - timing.readyAt, now - timing.startAt)
        val appContext = context.applicationContext
        appContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY_TIMING, text).apply()
        executor.execute { writeLogLine("启动耗时 $text", appContext) }
    }

    /** 最近一次启动的耗时说明（不含「启动耗时」前缀）；还没有记录时返回空字符串。 */
    fun lastStartupTiming(context: Context): String =
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getString(KEY_TIMING, "").orEmpty()

    private fun formatTiming(t: Timing, firstMs: Long, totalMs: Long): String {
        fun sec(ms: Long) = String.format(Locale.US, "%.1fs", ms / 1000.0)
        val python = if (t.pythonWasRunning) "0s（已在运行）" else sec(t.pythonMs)
        return "总 ${sec(totalMs)}：Python $python · 服务 ${sec(t.serverMs)} · 就绪 ${sec(t.readyMs)} · 首屏 ${sec(firstMs)}"
    }

    /** 经 Python 的 logging 写进 fitlog.log（和其他日志同格式）；失败时直接追加到日志文件。 */
    private fun writeLogLine(line: String, context: Context) {
        val ok = runCatching {
            Python.getInstance().getModule("logging").callAttr("getLogger", "app.startup").callAttr("info", line)
        }.isSuccess
        if (ok) return
        runCatching {
            val logFile = File(File(PythonRuntime.dataDir(context), "logs").apply { mkdirs() }, "fitlog.log")
            logFile.appendText(line + "\n", Charsets.UTF_8)
        }.onFailure { Log.w("FitlogServer", "写启动耗时日志失败：${it.message}") }
    }

    private fun getOrCreateToken(): String {
        appToken?.let { return it }
        synchronized(lock) {
            appToken?.let { return it }
            val bytes = ByteArray(32)
            SecureRandom().nextBytes(bytes)
            val generated = bytes.joinToString("") { "%02x".format(it) }
            appToken = generated
            return generated
        }
    }

    private fun readLogTail(entryModule: PyObject?, dataDir: File): String {
        val fromPy = runCatching {
            entryModule?.callAttr("read_log_tail", 60)?.toString().orEmpty()
        }.getOrDefault("")
        if (fromPy.isNotBlank()) {
            return fromPy
        }
        val logFile = File(File(dataDir, "logs"), "fitlog.log")
        if (!logFile.isFile) {
            return "（尚无日志文件：${logFile.absolutePath}）"
        }
        return runCatching {
            logFile.readLines(Charsets.UTF_8).takeLast(60).joinToString("\n")
        }.getOrElse { "（读取日志失败：${it.message}）" }
    }

    private fun publishFailure(error: String, logTail: String) {
        publishState(State.Failed(error = error, logTail = logTail))
    }

    private fun publishState(newState: State) {
        synchronized(lock) {
            state = newState
        }
        notifyListeners(newState)
    }

    private fun notifyListeners(snapshot: State) {
        val copy = synchronized(lock) { listeners.toList() }
        mainHandler.post {
            for (listener in copy) {
                listener(snapshot)
            }
        }
    }
}
