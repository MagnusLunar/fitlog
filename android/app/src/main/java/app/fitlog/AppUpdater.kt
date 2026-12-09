package app.fitlog

import android.content.Context
import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.Locale
import java.util.concurrent.Executors

/**
 * APP 内更新（任务 062）：先备份数据，再从 GitHub Release 下载安装包、核对 SHA-256，
 * 核对通过后交给 MainActivity 调起系统安装界面（装不装由用户在系统弹窗里点）。
 *
 * - 下载地址只接受本仓库 Release 下面的地址；哈希必须是 64 位十六进制；版本必须比当前新。
 * - 安装包放在 cache/update/，装好新版后下次启动由 [cleanup] 删掉旧的。
 * - 安卓自己还会检查签名：签名和已装的不一样时系统拒绝覆盖安装。
 * - 状态（stage）：idle / backup / download / verify / install / ready / error，
 *   每次变化都通过 [listener] 在主线程通知 MainActivity，再转给网页的 fitlog:update-state 事件。
 */
object AppUpdater {

    const val URL_PREFIX = "https://github.com/MagnusLunar/fitlog/releases/download/"
    private const val DIR = "update"
    private val VERSION_RE = Regex("""^(\d+)\.(\d+)\.(\d+)$""")
    private val SHA_RE = Regex("""^[0-9a-f]{64}$""")

    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "fitlog-update").apply { isDaemon = true }
    }
    private val mainHandler = Handler(Looper.getMainLooper())

    @Volatile
    private var state: JSONObject = stateJson("idle")

    @Volatile
    private var running = false

    /** 下载并核对通过、等待安装的文件。 */
    @Volatile
    var readyFile: File? = null
        private set

    /** 状态变化回调（主线程）。MainActivity 在前台时设置。 */
    @Volatile
    var listener: ((JSONObject) -> Unit)? = null

    fun status(): String = state.toString()

    fun currentVersion(context: Context): String =
        runCatching { context.packageManager.getPackageInfo(context.packageName, 0).versionName }
            .getOrNull().orEmpty()

    fun parseVersion(text: String?): List<Int>? {
        val m = VERSION_RE.matchEntire(text.orEmpty().trim()) ?: return null
        return m.groupValues.drop(1).map { it.toInt() }
    }

    fun isNewer(latest: String?, current: String?): Boolean {
        val l = parseVersion(latest) ?: return false
        val c = parseVersion(current) ?: return false
        for (i in 0 until 3) {
            if (l[i] != c[i]) return l[i] > c[i]
        }
        return false
    }

    /**
     * 网页点「下载并安装」时调用。json = {version, url, sha256, size}。
     * 返回 "ok" / "busy" / "invalid:<原因>"。
     */
    fun start(context: Context, port: Int, json: String): String {
        if (running) return "busy"
        val appContext = context.applicationContext
        val req = runCatching { JSONObject(json) }.getOrNull() ?: return "invalid:参数格式不对"
        val version = req.optString("version")
        val url = req.optString("url")
        val sha256 = req.optString("sha256").lowercase(Locale.ROOT)
        val size = req.optLong("size", 0L)
        val current = currentVersion(appContext)
        if (!url.startsWith(URL_PREFIX) || url.contains("..")) return "invalid:下载地址不在本项目的 GitHub Release 下"
        if (!SHA_RE.matches(sha256)) return "invalid:缺少安装包哈希"
        if (!isNewer(version, current)) return "invalid:不是更新的版本"

        // 已经下载好同一个版本：直接去安装
        val ready = readyFile
        if (ready != null && ready.exists() && ready.name == apkName(version)) {
            emit(stateJson("install", version = version))
            return "ok"
        }

        running = true
        readyFile = null
        executor.execute {
            try {
                emit(stateJson("backup", version = version, message = "正在备份数据…"))
                val backupPath = try {
                    AutoBackup.backupBeforeUpdate(appContext, port, current)
                } catch (e: Exception) {
                    throw IOException("备份失败，没有更新：${e.message ?: e.javaClass.simpleName}")
                }
                val file = download(appContext, url, version, sha256, size)
                readyFile = file
                LifecycleLog.log(appContext, "update", "已下载并核对 ${file.name}（备份在 下载/$backupPath）")
                emit(stateJson("install", version = version, message = "数据已备份到 下载/$backupPath"))
            } catch (e: Exception) {
                LifecycleLog.log(appContext, "update", "失败：${e.message ?: e.javaClass.simpleName}")
                emit(stateJson("error", version = version, message = e.message ?: "更新失败"))
            } finally {
                running = false
            }
        }
        return "ok"
    }

    /** MainActivity 调起系统安装后，或用户没给安装权限时，回到「已下载，等待安装」。 */
    fun markReady(message: String) {
        val file = readyFile ?: return
        val version = file.name.removePrefix("fitlog-").removeSuffix(".apk")
        emit(stateJson("ready", version = version, message = message))
    }

    private fun download(context: Context, url: String, version: String, sha256: String, size: Long): File {
        val dir = File(context.cacheDir, DIR).apply { mkdirs() }
        dir.listFiles()?.forEach { runCatching { it.delete() } }
        val part = File(dir, apkName(version) + ".part")
        val target = File(dir, apkName(version))
        emit(stateJson("download", version = version, pct = 0, message = "正在下载…"))

        val conn = URL(url).openConnection() as HttpURLConnection
        conn.connectTimeout = 20_000
        conn.readTimeout = 60_000
        conn.instanceFollowRedirects = true
        conn.setRequestProperty("User-Agent", "fitlog/${currentVersion(context)} updater")
        val digest = MessageDigest.getInstance("SHA-256")
        try {
            val code = conn.responseCode
            if (code !in 200..299) throw IOException("下载失败（HTTP $code）")
            val total = conn.contentLengthLong.takeIf { it > 0 } ?: size
            var done = 0L
            var lastPct = -1
            var lastEmitAt = 0L
            conn.inputStream.use { input ->
                part.outputStream().use { output ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        output.write(buf, 0, n)
                        digest.update(buf, 0, n)
                        done += n
                        if (total > 0) {
                            val pct = ((done * 100) / total).toInt().coerceIn(0, 100)
                            val now = System.currentTimeMillis()
                            if (pct != lastPct && now - lastEmitAt >= 150) {
                                lastPct = pct
                                lastEmitAt = now
                                emit(stateJson("download", version = version, pct = pct, message = "正在下载…"))
                            }
                        }
                    }
                }
            }
        } catch (e: IOException) {
            part.delete()
            throw if (e.message?.startsWith("下载失败") == true) e else IOException("下载中断，请检查网络后重试")
        } finally {
            conn.disconnect()
        }

        emit(stateJson("verify", version = version, pct = 100, message = "正在核对安装包…"))
        val actual = digest.digest().joinToString("") { "%02x".format(it) }
        if (actual != sha256) {
            part.delete()
            throw IOException("安装包核对不通过（文件不完整或被改动），已删除")
        }
        if (!part.renameTo(target)) {
            part.delete()
            throw IOException("保存安装包失败")
        }
        return target
    }

    /** 启动时调用：删掉不比当前版本新的安装包（说明已经装上了或已过时）。 */
    fun cleanup(context: Context) {
        val dir = File(context.cacheDir, DIR)
        if (!dir.isDirectory || running) return
        val current = currentVersion(context)
        dir.listFiles()?.forEach { f ->
            val v = f.name.removePrefix("fitlog-").removeSuffix(".part").removeSuffix(".apk")
            if (f.name.endsWith(".part") || !isNewer(v, current)) {
                runCatching { f.delete() }
            }
        }
    }

    private fun apkName(version: String) = "fitlog-$version.apk"

    private fun stateJson(stage: String, version: String = "", pct: Int = -1, message: String = ""): JSONObject =
        JSONObject().apply {
            put("stage", stage)
            put("version", version)
            if (pct >= 0) put("pct", pct)
            put("message", message)
        }

    private fun emit(s: JSONObject) {
        state = s
        mainHandler.post { listener?.invoke(s) }
    }
}
