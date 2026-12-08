package app.fitlog

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log

/**
 * AlarmManager 闹钟到点（主闹钟 / 「稍后」闹钟）。
 * goAsync + 后台线程：主线程立刻返回，每条路径最后都会 finish()。
 */
class ReminderReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext
        val action = intent.action
        val tag = intent.getStringExtra(ReminderItem.EXTRA_TAG)
        val pending = goAsync()
        Thread({
            try {
                when (action) {
                    ReminderScheduler.ACTION_ALARM -> ReminderEngine.handleAlarm(app)
                    ReminderScheduler.ACTION_SNOOZE_DUE -> ReminderEngine.handleSnoozeDue(app, tag)
                }
            } catch (t: Throwable) {
                Log.w("ReminderReceiver", "处理闹钟失败", t)
            } finally {
                pending.finish()
            }
        }, "fitlog-reminder-receiver").start()
    }
}
