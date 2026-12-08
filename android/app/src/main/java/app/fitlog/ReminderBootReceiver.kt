package app.fitlog

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log

/**
 * 开机、改时间、改时区、APP 升级之后重新排闹钟（系统会清掉所有闹钟）。
 * 开机 / 改时间：只用缓存排下一个，不启动 Python。
 * 改时区 / 升级：缓存里的毫秒时间是按旧时区 / 旧版本算的（升级后第一次根本没有缓存），
 * 先用缓存排上，再后台调 Python 重算一遍。
 */
class ReminderBootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext
        val action = intent.action
        val pending = goAsync()
        Thread({
            try {
                ReminderScheduler.rearm(app)
                if (action == Intent.ACTION_TIMEZONE_CHANGED || action == Intent.ACTION_MY_PACKAGE_REPLACED) {
                    // Python 重算放在单独线程里限时等，防止拖到系统的接收器时限
                    val worker = Thread({ ReminderScheduler.sync(app) }, "fitlog-reminder-boot-sync")
                    worker.isDaemon = true
                    worker.start()
                    worker.join(8000L)
                }
            } catch (t: Throwable) {
                Log.w("ReminderBootReceiver", "开机后重排提醒失败", t)
            } finally {
                pending.finish()
            }
        }, "fitlog-reminder-boot").start()
    }
}
