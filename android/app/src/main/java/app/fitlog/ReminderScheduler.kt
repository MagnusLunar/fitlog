package app.fitlog

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.time.ZoneId

/**
 * 计划提醒的闹钟调度。
 *
 * 数据只会在 APP 前台时改变，所以：
 * - Python 的 schedule_json 给出未来 7 天所有需要醒来检查的时间点，缓存在 SharedPreferences；
 * - 只给「最近的一个」时间点排一个 AlarmManager 闹钟（同一时刻多个计划合并成一次唤醒）；
 * - 闹钟到点后由 [ReminderEngine] 实时调用 Python 判断要不要弹，处理完再重新同步、排下一个；
 * - 「稍后」另用单独的闹钟（以 tag 区分，可以同时存在多个）。
 */
object ReminderScheduler {

    const val ACTION_ALARM = "app.fitlog.action.REMINDER_ALARM"
    const val ACTION_SNOOZE_DUE = "app.fitlog.action.REMINDER_SNOOZE_DUE"

    private const val TAG = "ReminderScheduler"
    private const val PREFS = "fitlog_reminders"
    private const val KEY_SCHEDULE = "schedule"
    private const val KEY_SNOOZES = "snoozes"
    private const val MAIN_REQUEST_CODE = 5301
    private const val SLACK_MS = 1000L
    private const val SYNC_DAYS = 7
    const val SNOOZE_MS = 30L * 60L * 1000L
    /** 和 Python 的 CLAIM_WINDOW_MINUTES 一致：迟到超过 15 分钟的算「错过」，不再弹。 */
    const val CLAIM_WINDOW_MS = 15L * 60L * 1000L

    /** Python 同步（schedule_json）串行；排闹钟 / 读写缓存另用一把锁，两者互不等待。 */
    private val syncLock = Any()
    private val storeLock = Any()

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    // ---------------- 同步：Python → 缓存 → 排闹钟 ----------------

    /** 在后台线程里同步，调用方不用等。 */
    fun syncAsync(context: Context) {
        val app = context.applicationContext
        Thread({ sync(app) }, "fitlog-reminder-sync").apply { isDaemon = true }.start()
    }

    /** 阻塞：问 Python 要最新的时间表、存缓存、排下一个闹钟。Python 不可用时退回用旧缓存排。 */
    fun sync(context: Context) {
        val app = context.applicationContext
        synchronized(syncLock) {
            try {
                val json = PythonRuntime.bridge(app).callAttr("schedule_json", SYNC_DAYS).toString()
                saveSchedule(app, json)
            } catch (t: Throwable) {
                Log.w(TAG, "同步提醒时间表失败，沿用旧缓存", t)
            }
            rearm(app)
        }
    }

    fun saveSchedule(context: Context, json: String) {
        synchronized(storeLock) {
            prefs(context).edit().putString(KEY_SCHEDULE, json).commit()
        }
    }

    private fun readSchedule(context: Context): List<ReminderItem> {
        val raw = synchronized(storeLock) { prefs(context).getString(KEY_SCHEDULE, null) } ?: return emptyList()
        return try {
            ReminderItem.parseList(raw)
        } catch (t: Throwable) {
            Log.w(TAG, "提醒缓存解析失败", t)
            emptyList()
        }
    }

    /** Python 起不来 / 超时时的兜底：缓存里「刚到点、还没过 15 分钟」的条目（不写 PlanAlert）。 */
    fun fallbackItems(context: Context, nowMs: Long = System.currentTimeMillis()): List<ReminderItem> =
        readSchedule(context).filter { it.atMs <= nowMs && it.atMs > nowMs - CLAIM_WINDOW_MS }

    // ---------------- 主闹钟：只排最近的一个 ----------------

    private fun mainPendingIntent(context: Context): PendingIntent {
        val intent = Intent(context, ReminderReceiver::class.java).setAction(ACTION_ALARM)
        return PendingIntent.getBroadcast(
            context,
            MAIN_REQUEST_CODE,
            intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }

    private fun setAlarm(context: Context, atMs: Long, pi: PendingIntent) {
        val am = context.getSystemService(AlarmManager::class.java) ?: return
        val exactOk = Build.VERSION.SDK_INT < Build.VERSION_CODES.S || am.canScheduleExactAlarms()
        try {
            if (exactOk) {
                am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, atMs, pi)
            } else {
                am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, atMs, pi)
            }
        } catch (_: SecurityException) {
            // 精确闹钟权限被收回：退回不精确闹钟，晚几分钟也比不响强
            am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, atMs, pi)
        }
    }

    /** 用缓存排下一个主闹钟（没有就取消）；同时把「稍后」闹钟也补排一遍。不需要 Python。 */
    fun rearm(context: Context) {
        val app = context.applicationContext
        synchronized(storeLock) {
            val now = System.currentTimeMillis()
            val pi = mainPendingIntent(app)
            // 同一时刻多个计划到点：atMs 相同，自然合并成一次唤醒
            val next = readSchedule(app).map { it.atMs + SLACK_MS }.filter { it > now }.minOrNull()
            if (next == null) {
                app.getSystemService(AlarmManager::class.java)?.cancel(pi)
            } else {
                setAlarm(app, next, pi)
            }
            rearmSnoozesLocked(app, now)
        }
    }

    // ---------------- 「稍后」 ----------------

    private fun snoozePendingIntent(context: Context, tag: String): PendingIntent {
        val intent = Intent(context, ReminderReceiver::class.java)
            .setAction(ACTION_SNOOZE_DUE)
            .setData(Uri.parse("fitlog://snooze/${Uri.encode(tag)}"))
            .putExtra(ReminderItem.EXTRA_TAG, tag)
        return PendingIntent.getBroadcast(
            context,
            ReminderNotifier.notificationId(tag),
            intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }

    private fun readSnoozesLocked(context: Context): MutableList<Pair<Long, ReminderItem>> {
        val raw = prefs(context).getString(KEY_SNOOZES, null) ?: return mutableListOf()
        return try {
            val arr = JSONArray(raw)
            (0 until arr.length()).map {
                val o = arr.getJSONObject(it)
                o.optLong("snooze_at_ms") to ReminderItem.fromJson(o)
            }.toMutableList()
        } catch (t: Throwable) {
            Log.w(TAG, "稍后列表解析失败", t)
            mutableListOf()
        }
    }

    private fun writeSnoozesLocked(context: Context, list: List<Pair<Long, ReminderItem>>) {
        val arr = JSONArray()
        list.forEach { (at, item) -> arr.put(item.toJson().put("snooze_at_ms", at)) }
        prefs(context).edit().putString(KEY_SNOOZES, arr.toString()).commit()
    }

    /**
     * 「稍后」：30 分钟后再检查一次。如果 30 分钟后已经不是通知所属的那一天，就不再排。
     * 「那一天」按 Python 给的逻辑日结束时间 dayEndMs 判断（设置里「一天从几点开始」，默认 0 点即午夜）；
     * 没带 dayEndMs 的旧条目退回按日历日期判断。返回是否排上了。
     */
    fun scheduleSnooze(context: Context, item: ReminderItem, nowMs: Long = System.currentTimeMillis()): Boolean {
        val app = context.applicationContext
        val at = nowMs + SNOOZE_MS
        if (item.dayEndMs > 0L) {
            if (at >= item.dayEndMs) return false
        } else {
            val atDate = Instant.ofEpochMilli(at).atZone(ZoneId.systemDefault()).toLocalDate().toString()
            if (item.localDate.isNotEmpty() && atDate != item.localDate) return false
        }
        synchronized(storeLock) {
            val list = readSnoozesLocked(app).filter { it.second.tag != item.tag }.toMutableList()
            list.add(at to item)
            writeSnoozesLocked(app, list)
            setAlarm(app, at, snoozePendingIntent(app, item.tag))
        }
        return true
    }

    /** 「稍后」闹钟到点：取出并删除这一条。 */
    fun takeSnooze(context: Context, tag: String): ReminderItem? {
        val app = context.applicationContext
        synchronized(storeLock) {
            val list = readSnoozesLocked(app)
            val hit = list.firstOrNull { it.second.tag == tag } ?: return null
            writeSnoozesLocked(app, list.filter { it.second.tag != tag })
            return hit.second
        }
    }

    /** 开机 / 改时间后补排「稍后」闹钟：还没到点的照排；刚过点（30 分钟内）的几秒后补弹；更早的丢掉。 */
    private fun rearmSnoozesLocked(context: Context, now: Long) {
        val list = readSnoozesLocked(context)
        if (list.isEmpty()) return
        val keep = list.filter { it.first > now - SNOOZE_MS }
        if (keep.size != list.size) writeSnoozesLocked(context, keep)
        keep.forEach { (at, item) ->
            setAlarm(context, maxOf(at, now + 3000L), snoozePendingIntent(context, item.tag))
        }
    }
}
