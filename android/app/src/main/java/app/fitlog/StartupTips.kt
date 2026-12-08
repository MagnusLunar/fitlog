package app.fitlog

import android.content.Context
import kotlin.random.Random

/**
 * 启动界面的「小技巧」。每条都对应 APP 里真实存在的功能，一句话，不超过 28 个字。
 * 改动这个列表时，tests/test_task054_general_tab.py 会检查条数和字数。
 */
object StartupTips {

    val TIPS: List<String> = listOf(
        "点底部的「＋」，快速记饮食、体重或运动。",
        "快速记录里点「+300ml」，一下记一杯水。",
        "快速记录的「常用」页，列出你最常吃的食物。",
        "给食物点 ☆ 收藏，快速记录里直接选。",
        "饮食页的输入框，写一句话就能记下一餐。",
        "输入框旁的相机键，拍营养成分表自动识别。",
        "新建食物时点「从标签识别」，不用手动输入。",
        "每餐标题行的「复制前一天」，一键带入昨天。",
        "首页、饮食、运动页的周条，左右滑动换周。",
        "运动、体重、计划页的月历，左右滑动换月。",
        "更多 → 计划，可以设喝水和打卡的提醒。",
        "提醒通知上能直接点「喝了」或「完成」。",
        "体重页点 📏，可以记录围度。",
        "设置 → 目标，可按体重自动推荐每日目标。",
        "设置 → 通用，可以导出 CSV 或备份数据。",
        "食物库能新建自制菜谱，按原料算热量。",
        "运动页右上角的训练日，可存常练的动作组合。",
        "动作库里点 ☆ 可以收藏常练的动作。",
        "运动页右上角有训练评估和动作库入口。",
        "更多 → 周期回顾，可以看周回顾和月回顾。",
        "设置 → 通用 → 通知权限，检查提醒是否开启。",
    )

    private const val PREFS = "fitlog_startup"
    private const val KEY_LAST_TIP = "last_tip"

    /** 随机取一条，和上一次显示的不重复（上一条的序号记在 SharedPreferences 里，重启 APP 后也生效）。 */
    fun pick(context: Context): String {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val last = prefs.getInt(KEY_LAST_TIP, -1)
        var index = Random.nextInt(TIPS.size)
        if (index == last) {
            index = (index + 1 + Random.nextInt(TIPS.size - 1)) % TIPS.size
        }
        prefs.edit().putInt(KEY_LAST_TIP, index).apply()
        return TIPS[index]
    }
}
