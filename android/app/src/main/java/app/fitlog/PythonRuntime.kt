package app.fitlog

import android.content.Context
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.util.TimeZone

/**
 * 进程级 Python 启动入口：[FitlogServer]（内嵌服务）和提醒接收器共用同一把锁，
 * 不会并发初始化 Chaquopy（Python.start 重复调用会抛异常）。
 *
 * 锁只在 Python.start 那几秒里持有；之后各自调用 Python 不互相阻塞。
 * Python 侧 native_bridge.init 和 android_entry.start_server 共用 android_entry._lock，
 * 内嵌服务已在运行时 init 什么都不做。
 */
object PythonRuntime {

    private val lock = Any()

    fun ensureStarted(context: Context) {
        synchronized(lock) {
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(context.applicationContext))
            }
        }
    }

    /** 和 [FitlogServer] 一致：filesDir/data。 */
    fun dataDir(context: Context): File =
        File(context.applicationContext.filesDir, "data").apply { mkdirs() }

    /** 启动 Python（如果还没启动）并初始化 app.native_bridge（不启动 uvicorn，幂等）。 */
    fun bridge(context: Context): PyObject {
        ensureStarted(context)
        val module = Python.getInstance().getModule("app.native_bridge")
        module.callAttr(
            "init",
            dataDir(context).absolutePath,
            TimeZone.getDefault().id,
        )
        return module
    }
}
