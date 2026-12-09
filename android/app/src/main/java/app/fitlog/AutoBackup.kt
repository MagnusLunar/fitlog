package app.fitlog

import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.webkit.CookieManager
import android.widget.Toast
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.Proxy
import java.net.URL
import java.util.concurrent.Executors

/**
 * 每周自动备份（任务 059 B5）。
 *
 * APP 启动或回到前台时问本地服务 /settings/backup/status：距上次备份（手动或自动）满 7 天就下载
 * /settings/backup?auto=1，用 MediaStore 存到「下载/热量账本/热量账本-自动备份-YYYY-MM-DD.db」，
 * 写成功后 POST /settings/backup/auto-done 记时间。自己存过的文件 URI 记在 SharedPreferences，
 * 只留最近 4 份，更早的删掉（重装后失去所有权删不掉的就不管了）。
 */
object AutoBackup {

    private const val PREFS = "fitlog_auto_backup"
    private const val KEY_URIS = "uris"
    private const val KEY_UPDATE_URIS = "update_uris"
    private const val SUB_DIR = "热量账本"
    private const val CHECK_INTERVAL_MS = 30 * 60 * 1000L

    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "fitlog-auto-backup").apply { isDaemon = true }
    }
    private val mainHandler = Handler(Looper.getMainLooper())

    @Volatile
    private var lastCheckAt = 0L

    @Volatile
    private var running = false

    fun maybeRun(context: Context, port: Int) {
        if (port <= 0 || running) return
        val now = System.currentTimeMillis()
        if (now - lastCheckAt < CHECK_INTERVAL_MS) return
        lastCheckAt = now
        running = true
        val appContext = context.applicationContext
        executor.execute {
            try {
                run(appContext, port)
            } catch (e: Exception) {
                LifecycleLog.log(appContext, "autoBackup", "失败：${e.message ?: e.javaClass.simpleName}")
            } finally {
                running = false
            }
        }
    }

    private fun run(context: Context, port: Int) {
        val base = "http://127.0.0.1:$port"
        val status = JSONObject(String(request("$base/settings/backup/status", "GET").use { it.readBytes() }, Charsets.UTF_8))
        if (!status.optBoolean("due", false)) return
        val keep = status.optInt("keep", 4).coerceAtLeast(1)

        val (uri, fileName) = saveSnapshot(context, "$base/settings/backup?auto=1", null)

        // 写好了再记时间：写失败时下次回到前台还会重试
        request("$base/settings/backup/auto-done", "POST").close()
        prune(context, uri, keep, KEY_URIS)
        LifecycleLog.log(context, "autoBackup", "已保存 $fileName")
        mainHandler.post {
            Toast.makeText(context, "已自动备份到 下载/$SUB_DIR", Toast.LENGTH_LONG).show()
        }
    }

    /**
     * 更新前备份（任务 062）：同步执行，存成「下载/热量账本/热量账本-更新前备份-<当前版本>-YYYY-MM-DD.db」，
     * 只留最近 2 份。失败抛异常，由调用方决定要不要继续更新。
     */
    fun backupBeforeUpdate(context: Context, port: Int, currentVersion: String): String {
        if (port <= 0) throw IOException("本地服务还没启动")
        val day = java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.ROOT).format(java.util.Date())
        val name = "热量账本-更新前备份-$currentVersion-$day.db"
        val appContext = context.applicationContext
        val (uri, fileName) = saveSnapshot(appContext, "http://127.0.0.1:$port/settings/backup", name)
        prune(appContext, uri, 2, KEY_UPDATE_URIS)
        LifecycleLog.log(appContext, "update", "更新前备份 $fileName")
        return "$SUB_DIR/$fileName"
    }

    /** 下载本地服务给的备份文件，用 MediaStore 写进「下载/热量账本」；fixedName 为空时用服务返回的文件名。 */
    private fun saveSnapshot(context: Context, url: String, fixedName: String?): Pair<Uri, String> {
        val conn = open(url, "GET")
        try {
            if (conn.responseCode !in 200..299) throw IOException("HTTP ${conn.responseCode}")
            val fileName = fixedName
                ?: WebDownloader.extractFileName(conn.getHeaderField("Content-Disposition"))
                    ?.substringAfterLast('/')?.takeIf { it.isNotBlank() }
                ?: "热量账本-自动备份.db"
            val resolver = context.contentResolver
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, fileName)
                put(MediaStore.Downloads.MIME_TYPE, "application/octet-stream")
                put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/" + SUB_DIR)
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IOException("无法在下载目录创建文件")
            try {
                val out = resolver.openOutputStream(uri) ?: throw IOException("无法写入备份文件")
                out.use { output -> conn.inputStream.use { it.copyTo(output) } }
                resolver.update(uri, ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
            } catch (e: Exception) {
                runCatching { resolver.delete(uri, null, null) }
                throw e
            }
            return uri to fileName
        } finally {
            conn.disconnect()
        }
    }

    /** 记下新文件，只留最近 keep 份（key 区分自动备份和更新前备份两组）。 */
    private fun prune(context: Context, newUri: Uri, keep: Int, key: String) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val uris = prefs.getString(key, "").orEmpty()
            .split('\n').filter { it.isNotBlank() }.toMutableList()
        uris.add(newUri.toString())
        while (uris.size > keep) {
            val old = uris.removeAt(0)
            runCatching { context.contentResolver.delete(Uri.parse(old), null, null) }
        }
        prefs.edit().putString(key, uris.joinToString("\n")).apply()
    }

    private fun open(url: String, method: String): HttpURLConnection {
        val conn = URL(url).openConnection(Proxy.NO_PROXY) as HttpURLConnection
        conn.connectTimeout = 15_000
        conn.readTimeout = 60_000
        conn.requestMethod = method
        conn.instanceFollowRedirects = false
        val cookie = CookieManager.getInstance().getCookie(url)
        if (!cookie.isNullOrBlank()) conn.setRequestProperty("Cookie", cookie)
        if (method == "POST") {
            conn.doOutput = true
            conn.setFixedLengthStreamingMode(0)
        }
        return conn
    }

    /** 发请求并返回响应体；非 2xx 抛异常。 */
    private fun request(url: String, method: String): java.io.InputStream {
        val conn = open(url, method)
        val code = conn.responseCode
        if (code !in 200..299) {
            conn.disconnect()
            throw IOException("$url 返回 HTTP $code")
        }
        return conn.inputStream
    }
}
