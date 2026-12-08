package app.fitlog

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log

/** 通知上的按钮：「喝了 X ml / 完成」和「稍后」。goAsync + 后台线程，每条路径最后都会 finish()。 */
class ReminderActionReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext
        val item = ReminderItem.fromIntent(intent) ?: return
        val action = intent.action
        val pending = goAsync()
        Thread({
            try {
                when (action) {
                    ReminderNotifier.ACTION_DO -> ReminderEngine.handleDo(app, item)
                    ReminderNotifier.ACTION_SNOOZE -> ReminderEngine.handleSnooze(app, item)
                }
            } catch (t: Throwable) {
                Log.w("ReminderActionReceiver", "处理通知按钮失败", t)
                if (action == ReminderNotifier.ACTION_DO) {
                    runCatching { ReminderNotifier.showFailed(app, item) }
                }
            } finally {
                pending.finish()
            }
        }, "fitlog-reminder-action").start()
    }
}
