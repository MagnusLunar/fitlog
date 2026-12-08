package app.fitlog

import android.content.Intent
import org.json.JSONArray
import org.json.JSONObject

/**
 * 一条要弹出的计划提醒。字段来自 Python 的 native_bridge（due_json / schedule_json / snooze_check_json），
 * 也用来在通知按钮的 Intent 里往返传递。
 */
data class ReminderItem(
    val tag: String,
    val planId: Int,
    val slot: String,
    val kind: String,
    val localDate: String,
    val title: String,
    val body: String,
    val actionLabel: String,
    /** 只有 schedule_json 的条目才有：本地时区的毫秒时间戳。 */
    val atMs: Long = 0L,
    /** 这条提醒所属的「逻辑日」结束的时间戳（毫秒，见设置里「一天从几点开始」）；0 表示没带，退回按日历日期判断。 */
    val dayEndMs: Long = 0L,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("tag", tag)
        .put("plan_id", planId)
        .put("slot", slot)
        .put("kind", kind)
        .put("local_date", localDate)
        .put("title", title)
        .put("body", body)
        .put("action_label", actionLabel)
        .put("at_ms", atMs)
        .put("day_end_ms", dayEndMs)

    fun putExtras(intent: Intent): Intent = intent
        .putExtra(EXTRA_TAG, tag)
        .putExtra(EXTRA_PLAN_ID, planId)
        .putExtra(EXTRA_SLOT, slot)
        .putExtra(EXTRA_KIND, kind)
        .putExtra(EXTRA_DATE, localDate)
        .putExtra(EXTRA_TITLE, title)
        .putExtra(EXTRA_BODY, body)
        .putExtra(EXTRA_LABEL, actionLabel)
        .putExtra(EXTRA_DAY_END, dayEndMs)

    companion object {
        const val EXTRA_TAG = "fitlog_tag"
        const val EXTRA_PLAN_ID = "fitlog_plan_id"
        const val EXTRA_SLOT = "fitlog_slot"
        const val EXTRA_KIND = "fitlog_kind"
        const val EXTRA_DATE = "fitlog_date"
        const val EXTRA_TITLE = "fitlog_title"
        const val EXTRA_BODY = "fitlog_body"
        const val EXTRA_LABEL = "fitlog_label"
        const val EXTRA_DAY_END = "fitlog_day_end"

        fun fromJson(o: JSONObject): ReminderItem = ReminderItem(
            tag = o.optString("tag"),
            planId = o.optInt("plan_id"),
            slot = o.optString("slot"),
            kind = o.optString("kind", "count"),
            localDate = o.optString("local_date"),
            title = o.optString("title"),
            body = o.optString("body"),
            actionLabel = o.optString("action_label"),
            atMs = o.optLong("at_ms", 0L),
            dayEndMs = o.optLong("day_end_ms", 0L),
        )

        fun fromIntent(intent: Intent): ReminderItem? {
            val tag = intent.getStringExtra(EXTRA_TAG) ?: return null
            return ReminderItem(
                tag = tag,
                planId = intent.getIntExtra(EXTRA_PLAN_ID, 0),
                slot = intent.getStringExtra(EXTRA_SLOT).orEmpty(),
                kind = intent.getStringExtra(EXTRA_KIND) ?: "count",
                localDate = intent.getStringExtra(EXTRA_DATE).orEmpty(),
                title = intent.getStringExtra(EXTRA_TITLE).orEmpty(),
                body = intent.getStringExtra(EXTRA_BODY).orEmpty(),
                actionLabel = intent.getStringExtra(EXTRA_LABEL).orEmpty(),
                dayEndMs = intent.getLongExtra(EXTRA_DAY_END, 0L),
            )
        }

        /** 解析 Python 返回的 JSON 数组；解析不了抛 JSONException（调用方当作失败走兜底）。 */
        fun parseList(json: String): List<ReminderItem> {
            val arr = JSONArray(json)
            return (0 until arr.length()).map { fromJson(arr.getJSONObject(it)) }
        }
    }
}
