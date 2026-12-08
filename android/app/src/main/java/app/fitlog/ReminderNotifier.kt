package app.fitlog

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.graphics.drawable.Icon
import android.net.Uri

/** 计划提醒通知：渠道、样式、按钮。所有 PendingIntent 都带 FLAG_IMMUTABLE。 */
object ReminderNotifier {

    const val CHANNEL_ID = "plan_reminders"
    const val ACTION_DO = "app.fitlog.action.REMINDER_DO"
    const val ACTION_SNOOZE = "app.fitlog.action.REMINDER_SNOOZE"
    const val EXTRA_OPEN_PATH = "fitlog_open_path"
    const val PLANS_PATH = "/plans"

    private const val RESULT_TIMEOUT_MS = 4000L

    fun notificationId(tag: String): Int = tag.hashCode()

    fun ensureChannel(context: Context) {
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        if (nm.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(CHANNEL_ID, "计划提醒", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "打卡、喝水等计划到点时的提醒"
            enableVibration(true)
        }
        nm.createNotificationChannel(channel)
    }

    /** 点通知正文：打开 MainActivity 并进入 /plans。 */
    private fun openPlansIntent(context: Context, requestCode: Int): PendingIntent {
        val intent = Intent(context, MainActivity::class.java)
            .putExtra(EXTRA_OPEN_PATH, PLANS_PATH)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        return PendingIntent.getActivity(
            context,
            requestCode,
            intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }

    private fun buttonIntent(context: Context, item: ReminderItem, action: String): PendingIntent {
        val intent = item.putExtras(
            Intent(context, ReminderActionReceiver::class.java)
                .setAction(action)
                // data 让不同通知 / 不同按钮的 PendingIntent 互不覆盖
                .setData(Uri.parse("fitlog://reminder/${Uri.encode(item.tag)}/$action")),
        )
        return PendingIntent.getBroadcast(
            context,
            notificationId(item.tag) * 31 + action.hashCode(),
            intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }

    private fun builder(context: Context, item: ReminderItem): Notification.Builder {
        ensureChannel(context)
        val id = notificationId(item.tag)
        return Notification.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_plan)
            .setCategory(Notification.CATEGORY_REMINDER)
            .setAutoCancel(true)
            .setShowWhen(true)
            .setContentIntent(openPlansIntent(context, id))
    }

    private fun post(context: Context, id: Int, notification: Notification) {
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        // 没有通知权限时系统会直接忽略，不会抛异常
        nm.notify(id, notification)
    }

    private fun action(context: Context, label: String, pi: PendingIntent): Notification.Action =
        Notification.Action.Builder(Icon.createWithResource(context, R.drawable.ic_stat_plan), label, pi).build()

    /** 到点提醒：标题和正文与电脑版一致，下面两个按钮「喝了 X ml / 完成」和「稍后」。同一个 tag 会覆盖旧的。 */
    fun show(context: Context, item: ReminderItem) {
        val b = builder(context, item)
            .setContentTitle(item.title)
            .setContentText(item.body)
            .setStyle(Notification.BigTextStyle().bigText(item.body))
        if (item.actionLabel.isNotBlank()) {
            b.addAction(action(context, item.actionLabel, buttonIntent(context, item, ACTION_DO)))
        }
        b.addAction(action(context, "稍后", buttonIntent(context, item, ACTION_SNOOZE)))
        post(context, notificationId(item.tag), b.build())
    }

    /** 点了按钮后立刻把通知改成「记录中…」并去掉按钮（也避免连点）。更新时不再响铃。 */
    fun showBusy(context: Context, item: ReminderItem) {
        val n = builder(context, item)
            .setContentTitle(item.title)
            .setContentText("记录中…")
            .setOnlyAlertOnce(true)
            .build()
        post(context, notificationId(item.tag), n)
    }

    /** 记录成功：「✓ 已记录 …」，4 秒后系统自动取消。 */
    fun showDone(context: Context, item: ReminderItem, text: String) {
        val n = builder(context, item)
            .setContentTitle("✓ $text")
            .setOnlyAlertOnce(true)
            .setTimeoutAfter(RESULT_TIMEOUT_MS)
            .build()
        post(context, notificationId(item.tag), n)
    }

    /** 记录失败或超时：点通知进 APP 手动处理。 */
    fun showFailed(context: Context, item: ReminderItem) {
        val n = builder(context, item)
            .setContentTitle("没记上，点这里打开 APP")
            .setContentText(item.title)
            .setOnlyAlertOnce(true)
            .build()
        post(context, notificationId(item.tag), n)
    }

    fun cancel(context: Context, tag: String) {
        context.getSystemService(NotificationManager::class.java)?.cancel(notificationId(tag))
    }
}
