package app.fitlog

import android.animation.ObjectAnimator
import android.animation.ValueAnimator
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.text.Layout
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.StyleSpan
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewOutlineProvider
import android.view.animation.AccelerateDecelerateInterpolator
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView

/**
 * 启动界面（任务 054，样稿「乙」）：奶油色背景、正中 96dp 橙色圆 + 白色火焰、名字、细进度条、小技巧。
 *
 * 图标圆心必须落在整个窗口（含状态栏）的正中，所以这个 View 不加任何内边距：
 * 竖向 LinearLayout 里「上空白（权重 1）/ 圆 / 下半区（权重 1）」，上下两块空白等高，圆自然在正中；
 * 名字放在下半区顶部（距圆 18dp），不会把圆顶上去。进度条和小技巧单独贴在窗口底部。
 */
class LoadingScreen(context: Context) : FrameLayout(context) {

    private val brand = FrameLayout(context)
    private val tipView = TextView(context)
    private val barSegment = View(context)
    private var barAnimator: ObjectAnimator? = null

    /** 由 Activity 提供：它现在是否在前台（resumed）。不在前台时淡出动画可能不跑，所以直接隐藏（任务 055）。 */
    var activityResumed: () -> Boolean = { true }

    /** 淡出的兜底：动画没跑完（比如锁屏期间被系统暂停）也要在稍后强制隐藏，不能让启动界面盖住网页。 */
    private val fadeGuard = Runnable {
        if (visibility == View.VISIBLE) {
            hideNow("淡出超时")
        }
    }

    init {
        setBackgroundColor(BG_COLOR)
        layoutParams = LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT)
        buildBrand()
        addView(brand, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
    }

    private fun buildBrand() {
        // ---- 正中：图标 + 名字 ----
        val column = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        column.addView(View(context), LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, 0, 1f))

        val icon = FrameLayout(context).apply {
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(ORANGE)
            }
            // 淡淡的橙色投影
            elevation = dpF(10f)
            outlineProvider = ViewOutlineProvider.BACKGROUND
            outlineSpotShadowColor = Color.argb(110, 0xE9, 0x8A, 0x4F)
            outlineAmbientShadowColor = Color.argb(45, 0xE9, 0x8A, 0x4F)
            addView(
                ImageView(context).apply { setImageResource(R.drawable.ic_loading_flame) },
                LayoutParams(dp(96), dp(96)),
            )
        }
        column.addView(
            icon,
            LinearLayout.LayoutParams(dp(96), dp(96)).apply { gravity = Gravity.CENTER_HORIZONTAL },
        )

        val lower = FrameLayout(context)
        lower.addView(
            TextView(context).apply {
                text = "热量账本"
                setTextColor(NAME_COLOR)
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 21f)
                setTypeface(typeface, Typeface.BOLD)
                letterSpacing = 0.1f
                gravity = Gravity.CENTER
            },
            LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.CENTER_HORIZONTAL)
                .apply { topMargin = dp(18) },
        )
        column.addView(lower, LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, 0, 1f))
        brand.addView(column, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))

        // ---- 进度条：距底部 120dp，120×3dp 底条 + 45dp 小段来回移动（自绘，不用系统转圈） ----
        val track = FrameLayout(context).apply {
            background = roundRect(TRACK_COLOR)
        }
        barSegment.background = roundRect(ORANGE)
        track.addView(barSegment, LayoutParams(dp(BAR_SEGMENT_DP), dp(BAR_HEIGHT_DP)))
        brand.addView(
            track,
            LayoutParams(dp(BAR_WIDTH_DP), dp(BAR_HEIGHT_DP), Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL)
                .apply { bottomMargin = dp(120) },
        )

        // ---- 小技巧：进度条下方 14dp，左右各留 36dp，居中；固定 56dp 高、文字靠上，多一行也不会往上顶 ----
        tipView.apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            setTextColor(TIP_COLOR)
            gravity = Gravity.CENTER_HORIZONTAL or Gravity.TOP
            setLineSpacing(0f, 1.25f)
            maxLines = 3
            breakStrategy = Layout.BREAK_STRATEGY_BALANCED // 两行时尽量均匀，避免最后一行只剩一两个字
        }
        brand.addView(
            tipView,
            LayoutParams(LayoutParams.MATCH_PARENT, dp(56), Gravity.BOTTOM).apply {
                marginStart = dp(36)
                marginEnd = dp(36)
                bottomMargin = dp(50)
            },
        )
    }

    /** 是否显示品牌内容（图标、名字、进度条、小技巧）。Activity 重建而服务已就绪时只显示背景色，避免每次切回都闪一下。 */
    fun setBrandVisible(visible: Boolean) {
        if (visible) {
            if (brand.visibility != View.VISIBLE) {
                showTip()
                brand.visibility = View.VISIBLE
            } else if (tipView.text.isNullOrEmpty()) {
                showTip()
            }
            startBar()
        } else {
            brand.visibility = View.GONE
            stopBar()
        }
    }

    /** 重新显示启动界面（取消还在进行的淡出）。 */
    fun showAgain(brandVisible: Boolean) {
        LifecycleLog.log(context, "loading显示", "brand=$brandVisible")
        removeCallbacks(fadeGuard)
        animate().cancel()
        alpha = 1f
        visibility = View.VISIBLE
        setBrandVisible(brandVisible)
    }

    /** 页面加载完成：200ms 淡出后隐藏。 */
    fun fadeOut() {
        if (visibility != View.VISIBLE) return
        // 窗口看不见 / 没有焦点 / Activity 不在前台时动画可能根本不跑，会让启动界面一直盖着网页：直接隐藏
        if (!isShown || !hasWindowFocus() || !activityResumed()) {
            hideNow("无需动画：shown=$isShown focus=${hasWindowFocus()} resumed=${activityResumed()}")
            return
        }
        LifecycleLog.log(context, "loading淡出开始")
        animate().cancel()
        animate().alpha(0f).setDuration(FADE_MS).withEndAction {
            removeCallbacks(fadeGuard)
            visibility = View.GONE
            alpha = 1f
            stopBar()
            LifecycleLog.log(context, "loading淡出结束")
        }.start()
        removeCallbacks(fadeGuard)
        postDelayed(fadeGuard, FADE_MS + FADE_GUARD_EXTRA_MS)
    }

    /** 立刻隐藏（失败界面、回到前台兜底等）。reason 只写进诊断记录。 */
    fun hideNow(reason: String = "") {
        LifecycleLog.log(context, "loading立即隐藏", reason)
        removeCallbacks(fadeGuard)
        animate().cancel()
        visibility = View.GONE
        alpha = 1f
        stopBar()
    }

    private fun showTip() {
        val label = "小技巧"
        val builder = SpannableStringBuilder(label).apply {
            setSpan(ForegroundColorSpan(TIP_LABEL_COLOR), 0, length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            setSpan(StyleSpan(Typeface.BOLD), 0, length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            append("  ")
            append(StartupTips.pick(context))
        }
        tipView.text = builder
    }

    private fun startBar() {
        if (barAnimator?.isRunning == true) return
        // 往返一次 1.4 秒：单程 700ms，来回反向
        barAnimator = ObjectAnimator.ofFloat(
            barSegment,
            View.TRANSLATION_X,
            0f,
            dpF((BAR_WIDTH_DP - BAR_SEGMENT_DP).toFloat()),
        ).apply {
            duration = 700L
            repeatCount = ValueAnimator.INFINITE
            repeatMode = ValueAnimator.REVERSE
            interpolator = AccelerateDecelerateInterpolator()
            start()
        }
    }

    private fun stopBar() {
        barAnimator?.cancel()
        barAnimator = null
        barSegment.translationX = 0f
    }

    override fun onDetachedFromWindow() {
        stopBar()
        super.onDetachedFromWindow()
    }

    private fun roundRect(color: Int) = GradientDrawable().apply {
        shape = GradientDrawable.RECTANGLE
        cornerRadius = dpF(BAR_HEIGHT_DP / 2f)
        setColor(color)
    }

    private fun dp(value: Int): Int = dpF(value.toFloat()).toInt()

    private fun dpF(value: Float): Float =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value, resources.displayMetrics)

    companion object {
        val BG_COLOR: Int = Color.parseColor("#F6EEE6")
        private val ORANGE = Color.parseColor("#E98A4F")
        private val NAME_COLOR = Color.parseColor("#3A2F2A")
        private val TRACK_COLOR = Color.parseColor("#EADBCD")
        private val TIP_COLOR = Color.parseColor("#8A7F76")
        private val TIP_LABEL_COLOR = Color.parseColor("#C8703A")
        private const val BAR_WIDTH_DP = 120
        private const val BAR_SEGMENT_DP = 45
        private const val BAR_HEIGHT_DP = 3
        private const val FADE_MS = 200L
        private const val FADE_GUARD_EXTRA_MS = 500L
    }
}
