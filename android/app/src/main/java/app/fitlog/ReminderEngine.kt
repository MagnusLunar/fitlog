package app.fitlog

import android.content.Context
import android.util.Log
import com.chaquo.python.PyObject
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/**
 * 接收器里的业务流程。所有方法都会阻塞，只能在接收器自己开的后台线程里调用（不要放主线程）。
 * 调用 Python 一律放在单独的工作线程里并限时 [PY_TIMEOUT_SEC] 秒，超时就走兜底。
 */
object ReminderEngine {

    private const val TAG = "ReminderEngine"
    private const val PY_TIMEOUT_SEC = 8L
    /** 到点处理里，弹完通知后再多等多久让 Python 把新的时间表同步完（goAsync 总时限约 10 秒）。 */
    private const val SCHEDULE_EXTRA_WAIT_SEC = 1L

    /** 在工作线程里跑 Python，限时；失败 / 超时返回 null。 */
    private fun callPython(context: Context, block: (PyObject) -> String): String? {
        val result = AtomicReference<String?>(null)
        val done = CountDownLatch(1)
        Thread({
            try {
                result.set(block(PythonRuntime.bridge(context)))
            } catch (t: Throwable) {
                Log.w(TAG, "调用 Python 失败", t)
            } finally {
                done.countDown()
            }
        }, "fitlog-reminder-py").apply { isDaemon = true }.start()
        return if (done.await(PY_TIMEOUT_SEC, TimeUnit.SECONDS)) result.get() else null
    }

    // ---------------- 主闹钟到点 ----------------

    fun handleAlarm(context: Context) {
        val dueResult = AtomicReference<List<ReminderItem>?>(null)
        val dueDone = CountDownLatch(1)
        val scheduleDone = CountDownLatch(1)

        // 一个工作线程：先实时认领（due_json，和电脑版 claim_due 规则完全一致），
        // 再顺手把新的时间表同步下来，两步共用同一次 Python 初始化。
        Thread({
            try {
                val py = PythonRuntime.bridge(context)
                dueResult.set(ReminderItem.parseList(py.callAttr("due_json").toString()))
                dueDone.countDown()
                val schedule = py.callAttr("schedule_json", 7).toString()
                ReminderScheduler.saveSchedule(context, schedule)
            } catch (t: Throwable) {
                Log.w(TAG, "到点处理调用 Python 失败", t)
            } finally {
                dueDone.countDown()
                scheduleDone.countDown()
            }
        }, "fitlog-reminder-due").apply { isDaemon = true }.start()

        dueDone.await(PY_TIMEOUT_SEC, TimeUnit.SECONDS)
        val items = dueResult.get()
        if (items != null) {
            items.forEach { ReminderNotifier.show(context, it) }
        } else {
            // Python 起不来或超时：用缓存里这个时间点的兜底内容；不写 PlanAlert，
            // 下次打开 APP 时由正常流程处理成 missed 或 quiet
            ReminderScheduler.fallbackItems(context).forEach { ReminderNotifier.show(context, it) }
        }
        // 无论如何先用缓存把下一个闹钟排上（已处理的条目时间已过，自然被跳过）
        ReminderScheduler.rearm(context)
        // 给同步一点点时间；同步完成后再按最新时间表排一次
        if (scheduleDone.await(SCHEDULE_EXTRA_WAIT_SEC, TimeUnit.SECONDS)) {
            ReminderScheduler.rearm(context)
        } else {
            // 同步还没完成：让它在自己的线程里完成后再排，这里不再等
            Thread({
                scheduleDone.await(30, TimeUnit.SECONDS)
                ReminderScheduler.rearm(context)
            }, "fitlog-reminder-rearm").apply { isDaemon = true }.start()
        }
    }

    // ---------------- 「稍后」到点 ----------------

    fun handleSnoozeDue(context: Context, tag: String?) {
        if (tag.isNullOrEmpty()) return
        val saved = ReminderScheduler.takeSnooze(context, tag) ?: return
        val json = callPython(context) {
            it.callAttr("snooze_check_json", saved.planId, saved.slot, saved.localDate).toString()
        }
        if (json == null) {
            // Python 失败：宁可多提醒一次，用稍后前的内容再弹
            ReminderNotifier.show(context, saved)
        } else if (json.trim() != "null") {
            // 按最新数据重新生成内容；不写 PlanAlert（原来那条已经记过）
            runCatching { ReminderItem.fromJson(JSONObject(json)) }
                .onSuccess { ReminderNotifier.show(context, it) }
                .onFailure { ReminderNotifier.show(context, saved) }
        }
        ReminderScheduler.rearm(context)
    }

    // ---------------- 通知按钮 ----------------

    fun handleDo(context: Context, item: ReminderItem) {
        ReminderNotifier.showBusy(context, item)
        val json = callPython(context) {
            it.callAttr("action_json", item.kind, item.planId, item.slot, item.localDate).toString()
        }
        var recorded = false
        var failed = true
        if (json != null) {
            val o = runCatching { JSONObject(json) }.getOrNull()
            if (o != null) {
                if (o.optBoolean("ok")) {
                    recorded = true
                    failed = false
                    ReminderNotifier.showDone(context, item, o.optString("text", "已记录"))
                } else if (o.optBoolean("already")) {
                    // 连点或已经在别处记过：不算失败，也不会重复记
                    failed = false
                    ReminderNotifier.showDone(context, item, "已记录过")
                }
            }
        }
        if (failed) {
            ReminderNotifier.showFailed(context, item)
        }
        if (recorded) {
            // APP 正在前台时让网页刷新计划卡和首页计划条
            MainActivity.dispatchRemindersChanged()
        }
        ReminderScheduler.syncAsync(context)
    }

    fun handleSnooze(context: Context, item: ReminderItem) {
        ReminderNotifier.cancel(context, item.tag)
        ReminderScheduler.scheduleSnooze(context, item)
    }
}
