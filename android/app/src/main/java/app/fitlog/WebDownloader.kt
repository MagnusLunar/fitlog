package app.fitlog

import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.webkit.CookieManager
import android.webkit.URLUtil
import android.widget.Toast
import java.io.IOException
import java.net.HttpURLConnection
import java.net.Proxy
import java.net.URL
import java.net.URLDecoder
import java.nio.charset.Charset
import java.util.concurrent.Executors

/**
 * WebView 文件下载处理器（Android 10 / API 29+）：
 * 在后台线程携带 WebView Cookie 下载文件，并通过 MediaStore.Downloads 写入系统「下载」目录。
 */
object WebDownloader {

    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "fitlog-download").apply { isDaemon = true }
    }
    private val mainHandler = Handler(Looper.getMainLooper())

    private val FILENAME_STAR_REGEX = Regex(
        """filename\*\s*=\s*(?:"([^"]+)"|([^;\s]+))""",
        RegexOption.IGNORE_CASE,
    )
    private val FILENAME_REGEX = Regex(
        """(?:^|[;\s])filename\s*=\s*(?:"((?:\\.|[^"])*)"|([^;\s]+))""",
        RegexOption.IGNORE_CASE,
    )

    fun download(
        context: Context,
        url: String?,
        userAgent: String?,
        contentDisposition: String?,
        mimeType: String?,
    ) {
        val appContext = context.applicationContext
        val targetUrl = url?.trim().orEmpty()
        if (!targetUrl.startsWith("http://", ignoreCase = true) &&
            !targetUrl.startsWith("https://", ignoreCase = true)
        ) {
            showToast(appContext, "下载失败：不支持的地址")
            return
        }

        executor.execute {
            try {
                val savedName = downloadToDownloads(
                    appContext = appContext,
                    urlString = targetUrl,
                    userAgent = userAgent,
                    fallbackDisposition = contentDisposition,
                    fallbackMimeType = mimeType,
                )
                showToast(appContext, "已保存到 下载/$savedName")
            } catch (e: Exception) {
                val reason = e.message?.takeIf { it.isNotBlank() } ?: e.javaClass.simpleName
                showToast(appContext, "下载失败：$reason")
            }
        }
    }

    private fun downloadToDownloads(
        appContext: Context,
        urlString: String,
        userAgent: String?,
        fallbackDisposition: String?,
        fallbackMimeType: String?,
    ): String {
        val parsedUrl = URL(urlString)
        val isLocal = parsedUrl.host.equals("127.0.0.1", ignoreCase = true) ||
            parsedUrl.host.equals("localhost", ignoreCase = true)
        val connection = (
            if (isLocal) parsedUrl.openConnection(Proxy.NO_PROXY) else parsedUrl.openConnection()
        ) as HttpURLConnection

        try {
            connection.connectTimeout = 15_000
            connection.readTimeout = 60_000
            connection.instanceFollowRedirects = true

            val cookie = CookieManager.getInstance().getCookie(urlString)
            if (!cookie.isNullOrBlank()) {
                connection.setRequestProperty("Cookie", cookie)
            }
            if (!userAgent.isNullOrBlank()) {
                connection.setRequestProperty("User-Agent", userAgent)
            }

            val status = connection.responseCode
            if (status !in 200..299) {
                throw IOException("服务器返回 HTTP $status")
            }

            val headerDisposition = connection.getHeaderField("Content-Disposition")
            val effectiveDisposition = headerDisposition?.takeIf { it.isNotBlank() } ?: fallbackDisposition
            val resolvedMime = normalizeMimeType(connection.contentType)
                ?: normalizeMimeType(fallbackMimeType)
                ?: "application/octet-stream"

            val rawName = extractFileName(effectiveDisposition)
                ?: URLUtil.guessFileName(urlString, effectiveDisposition, resolvedMime)
            val fileName = sanitizeFileName(rawName)

            val resolver = appContext.contentResolver
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, fileName)
                put(MediaStore.Downloads.MIME_TYPE, resolvedMime)
                put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                put(MediaStore.Downloads.IS_PENDING, 1)
            }

            val uri: Uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IOException("无法在下载目录创建文件")

            try {
                val out = resolver.openOutputStream(uri)
                    ?: throw IOException("无法打开目标文件写入流")
                out.use { output ->
                    connection.inputStream.use { input ->
                        input.copyTo(output)
                    }
                }

                val finishValues = ContentValues().apply {
                    put(MediaStore.Downloads.IS_PENDING, 0)
                }
                resolver.update(uri, finishValues, null, null)

                return queryDisplayName(appContext, uri) ?: fileName
            } catch (e: Exception) {
                runCatching { resolver.delete(uri, null, null) }
                throw e
            }
        } finally {
            connection.disconnect()
        }
    }

    internal fun extractFileName(contentDisposition: String?): String? {
        if (contentDisposition.isNullOrBlank()) {
            return null
        }

        // 优先解析 RFC 5987 filename*=UTF-8''...
        FILENAME_STAR_REGEX.find(contentDisposition)?.let { match ->
            val raw = (match.groupValues[1].ifEmpty { match.groupValues[2] }).trim()
            val decoded = decodeExtValue(raw)
            if (!decoded.isNullOrBlank()) {
                return decoded
            }
        }

        // 其次解析常规 filename="..." 或 filename=...
        FILENAME_REGEX.find(contentDisposition)?.let { match ->
            val quoted = match.groupValues[1]
            val plain = match.groupValues[2]
            val raw = if (quoted.isNotEmpty()) {
                quoted.replace("\\\"", "\"").replace("\\\\", "\\")
            } else {
                plain
            }.trim()
            if (raw.isNotBlank()) {
                return raw
            }
        }

        return null
    }

    private fun decodeExtValue(raw: String): String? {
        val firstQuote = raw.indexOf('\'')
        if (firstQuote < 0) {
            return percentDecode(raw, Charsets.UTF_8)
        }
        val secondQuote = raw.indexOf('\'', firstQuote + 1)
        if (secondQuote < 0) {
            return percentDecode(raw, Charsets.UTF_8)
        }
        val charsetName = raw.substring(0, firstQuote).trim().ifEmpty { "UTF-8" }
        val encoded = raw.substring(secondQuote + 1)
        val charset = runCatching { Charset.forName(charsetName) }.getOrDefault(Charsets.UTF_8)
        return percentDecode(encoded, charset)
    }

    private fun percentDecode(value: String, charset: Charset): String? {
        return runCatching {
            // URLDecoder 会把 '+' 解成空格，这里先转义保留原本的 '+'
            URLDecoder.decode(value.replace("+", "%2B"), charset.name())
        }.getOrNull()
    }

    private fun normalizeMimeType(raw: String?): String? {
        val cleaned = raw?.substringBefore(';')?.trim()?.lowercase()
        return cleaned?.takeIf { it.isNotBlank() && it.contains('/') }
    }

    private fun sanitizeFileName(raw: String?): String {
        val base = raw.orEmpty()
            .substringAfterLast('/')
            .substringAfterLast('\\')
            .replace(Regex("""[\u0000-\u001F\u007F]"""), "")
            .trim()
        return base.ifEmpty { "fitlog-download" }
    }

    private fun queryDisplayName(context: Context, uri: Uri): String? {
        return runCatching {
            context.contentResolver.query(
                uri,
                arrayOf(MediaStore.Downloads.DISPLAY_NAME),
                null,
                null,
                null,
            )?.use { cursor ->
                if (cursor.moveToFirst()) cursor.getString(0) else null
            }
        }.getOrNull()
    }

    private fun showToast(context: Context, message: String) {
        mainHandler.post {
            Toast.makeText(context, message, Toast.LENGTH_LONG).show()
        }
    }
}
