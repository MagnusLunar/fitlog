"""Jinja2 模板环境与公共上下文。"""

from __future__ import annotations

import math
import time
from decimal import ROUND_HALF_UP, Decimal

from app.web import HTMLResponse, Jinja2Templates, Request
from jinja2 import Undefined

from app import __version__
from app.config import APP_DIR
from app.security import is_app_mode
from app.services import diary as diary_service
from app.services import update_check
from app.services.foods import CATEGORIES as FOOD_CATEGORIES
from app.timeutil import day_start_hour, md_text, md_time_text, now_local, to_local, today_local

templates = Jinja2Templates(directory=str(APP_DIR / "templates"))

# 导航项：(路径, 名称)。每个阶段完成后在这里追加对应页面。
NAV_ITEMS: list[tuple[str, str]] = [
    ("/", "首页"),
    ("/diary", "饮食"),
    ("/weight", "体重"),
    ("/exercise", "运动"),
    ("/plans", "计划"),
    ("/reports", "周期回顾"),
    ("/ai", "AI 总结"),
    ("/settings", "设置"),
]

# 页面顶部的文件夹标签页：分组 → [(标签键, 地址, 名称)]。页面里 {% set folder = ("分组", "标签键") %} 即显示。
# 设置页的地址是本页分区的锚点，由 app.js 在页面内切换（每个标签一个分区）。
FOLDER_TABS: dict[str, list[tuple[str, str, str]]] = {
    "diary": [("diary", "/diary", "饮食记录"), ("foods", "/foods", "食物库")],
    "exercise": [("overview", "/exercise", "运动概览"), ("workout", "/exercise/workout/new", "记录训练"),
                 ("days", "/exercise/days", "训练日"), ("evaluation", "/exercise/evaluation", "训练评估"),
                 ("movements", "/movements", "动作库")],
    "reports": [("weekly", "/reports?kind=weekly", "周回顾"), ("monthly", "/reports?kind=monthly", "月回顾"),
                ("balance", "/balance", "能量平衡明细")],
    "settings": [("profile", "#settings-profile", "个人资料"), ("goals", "#settings-goals", "目标"),
                 ("llm", "#settings-llm", "AI 模型"), ("exercise", "#settings-exercise", "运动参数"),
                 ("data", "#settings-data", "通用"), ("password", "#settings-password", "登录密码")],
}

# 手机端标签栏放不下长名字：这里给出简称（只在手机上显示，电脑端仍用上面的全称）
FOLDER_TAB_SHORT: dict[str, str] = {
    "weekly": "周", "monthly": "月", "balance": "能量平衡",
    "profile": "资料", "goals": "目标", "llm": "AI 模型", "exercise": "运动", "data": "通用", "password": "密码",
}

# 设置 → 通用 → 通知权限面板：各手机品牌的「自启动」「后台」菜单路径（任务 054）。
# match 是 Android 的 Build.MANUFACTURER（小写）里要包含的字样；autostart 为空表示这个品牌不需要这一步。
# 最后一项（key = other）是原生安卓及其他：本机品牌不在列表里时，第 2、3 步显示它的写法。
NOTIFY_BRANDS: list[dict[str, object]] = [
    {"key": "vivo", "label": "vivo / iQOO", "match": ["vivo", "iqoo"],
     "autostart": "应用详情 → 权限 → 自启动 → 打开",
     "background": "应用详情 → 耗电 → 允许后台高耗电"},
    {"key": "xiaomi", "label": "小米 / 红米", "match": ["xiaomi", "redmi"],
     "autostart": "应用详情 → 自启动 → 打开",
     "background": "应用详情 → 省电策略 → 无限制"},
    {"key": "oppo", "label": "OPPO / 一加 / realme", "match": ["oppo", "oneplus", "realme"],
     "autostart": "应用详情 → 耗电管理 → 允许自启动",
     "background": "应用详情 → 耗电管理 → 允许后台行为"},
    {"key": "huawei", "label": "华为 / 荣耀", "match": ["huawei", "honor"],
     "autostart": "设置 → 电池 → 应用启动管理 → 热量账本 → 关闭「自动管理」，打开「允许自启动」",
     "background": "同一页打开「允许后台活动」"},
    {"key": "samsung", "label": "三星", "match": ["samsung"],
     "autostart": "",
     "background": "应用详情 → 电池 → 不受限制"},
    {"key": "other", "label": "原生安卓及其他", "match": [],
     "autostart": "",
     "background": "应用详情 → 电池 → 不受限制"},
]

# 导航图标：24×24 描边图标的 path（见 base.html）
NAV_ICONS: dict[str, str] = {
    "/": "M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z",
    "/diary": "M7 3v8M4 3v5a3 3 0 0 0 6 0V3M7 11v10M17 3c-2 2-3 4.5-3 7.5V13h3zM17 13v8",
    "/foods": "M12 7a7 7 0 1 0 0.01 0M12 11V5a2 2 0 0 1 2-2h2v1a2 2 0 0 1-2 2h-2M10 10.5c1.33.67 2.67.67 4 0",   # 苹果（任务 061：原来和动作库同一个书本图标）
    "/weight": "M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2zM8 10a4 4 0 0 1 8 0zM12 10l1.5-2.5",
    "/exercise": "M6.5 6.5v11M17.5 6.5v11M3.5 9.5v5M20.5 9.5v5M6.5 12h11",
    "/plans": "M9 4h6M9 4a1 1 0 0 0-1 1v1h8V5a1 1 0 0 0-1-1M8 6H6a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V7a1 1 0 0 0-1-1h-2M9 13l2 2 4-4",
    "/movements": "M5 4h11l3 3v13H5zM9 9h6M9 13h6M9 17h3",
    "/reports": "M4 20V11M10 20V4M16 20v-7M21 20H3",
    "/balance": "M12 4v16M8 20h8M5 7h14M5 7l-2.5 6a3 3 0 0 0 5 0zM19 7l-2.5 6a3 3 0 0 0 5 0z",
    "/ai": "M7 4.5h10A3.5 3.5 0 0 1 20.5 8v8a3.5 3.5 0 0 1-3.5 3.5H7A3.5 3.5 0 0 1 3.5 16V8A3.5 3.5 0 0 1 7 4.5zM7.6 15.5 10 8.5l2.4 7M8.4 13.2h3.2M16 8.5v7",
    "/settings": "M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1M15 4v4M9 10v4M17 16v4",
    "/more": "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
}
APP_NAME = "热量账本"

# 导航高亮：这些路径前缀归属于哪个导航项
# 不在侧边栏里的页面归到哪个导航项：食物库属于饮食，动作库属于运动（都在页面顶部的文件夹标签里）
NAV_ALIASES: dict[str, str] = {"/recipes": "/diary", "/foods": "/diary", "/movements": "/exercise",
                               "/balance": "/reports"}   # /ai 自己是导航项
MOBILE_NAV_MORE_PREFIXES: tuple[str, ...] = ("/more", "/weight", "/plans", "/reports", "/balance", "/ai", "/settings")

STATE_LABELS: dict[str, str] = {"raw": "生", "cooked": "熟", "na": "不适用"}
SOURCE_LABELS: dict[str, str] = {"manual": "手动录入", "ai": "AI 估算", "recipe": "自制菜谱", "shikaka": "食卡卡"}
WEEKDAYS = "一二三四五六日"


def nav_active(path: str, href: str) -> bool:
    for prefix, target in NAV_ALIASES.items():
        if path.startswith(prefix):
            path = target
            break
    return path == href or (href != "/" and path.startswith(href))


def mobile_nav_active(path: str, href: str) -> bool:
    """手机底部 5 格导航高亮：体重 / 计划 / 周期回顾 / 能量平衡 / AI / 设置 / 更多都归到「更多」。"""
    if href == "/more":
        return any(path == p or path.startswith(p + "/") for p in MOBILE_NAV_MORE_PREFIXES)
    return nav_active(path, href)


def current_default_meal() -> tuple[str, str]:
    """当前时间对应的默认餐次：(key, 中文名)。"""
    key = diary_service.default_meal()
    return key, diary_service.MEAL_LABELS[key]


def tz_offset_minutes() -> int:
    """服务器配置时区此刻相对 UTC 的偏移分钟数（如 Asia/Shanghai 为 480）。"""
    offset = now_local().utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else 0


def quick_water_ml() -> int:
    """手机「＋」面板快捷喝水按钮的默认量（ml），读不到时用 300。"""
    try:
        from app import settings_store
        from app.db import new_session
        from app.settings_store import QuickSettings

        with new_session() as db:
            return settings_store.load(db, QuickSettings).quick_water_ml
    except Exception:  # noqa: BLE001
        return 300


def is_llm_ready() -> bool:
    """检查当前是否已配置 LLM（供导航页的拍标签入口同步判断，避免异步破坏文件选择手势）。"""
    try:
        from app import settings_store
        from app.db import new_session
        from app.settings_store import LLMSettings

        with new_session() as db:
            return settings_store.load(db, LLMSettings).configured
    except Exception:  # noqa: BLE001
        return False


# 页面外壳的配色按模块分：首页、饮食（含食物库、食谱）、体重用淡橙；其他页面用淡薄荷。
# 内容本身的颜色另按内容走（饮食 / 体重 = 橙，运动 = 薄荷），见 app.css 的设计变量。
FOOD_SHELL_PREFIXES = ("/diary", "/foods", "/recipes", "/weight", "/welcome")


def shell_for(path: str) -> str:
    return "food" if path == "/" or path.startswith(FOOD_SHELL_PREFIXES) else "move"


def weekday_cn(d) -> str:
    return "周" + WEEKDAYS[d.weekday()]


def day_hint() -> str:
    """「一天从几点开始」大于 0 且现在还没到这个钟点时，返回标题旁的小标签「凌晨 · 算 12/7」，否则返回空串。"""
    hour = day_start_hour()
    if hour <= 0 or now_local().hour >= hour:
        return ""
    day = today_local()
    return f"凌晨 · 算 {day.month}/{day.day}"


def day_title(day, today) -> tuple[str, str]:
    """首页 / 饮食页的相对日期标题 → (上方小字, 大标题)。"""
    wd = weekday_cn(day)
    diff = (today - day).days
    if diff == 0:
        return f"{day.month} 月 {day.day} 日 · {wd}", "今天"
    if diff == 1:
        return f"{day.month} 月 {day.day} 日 · {wd}", "昨天"
    return f"{day.year} 年 · {wd}", f"{day.month} 月 {day.day} 日"


def food_label(food) -> str:
    """带生 / 熟标记的食物名，如"鸡胸肉（生）"。"""
    if food.state in ("raw", "cooked"):
        return f"{food.name}（{STATE_LABELS[food.state]}）"
    return food.name


def fmt_num(value, digits: int = 1) -> str:
    """数字显示：去掉多余的 0；None 显示为空。"""
    if value is None or value == "" or isinstance(value, Undefined):
        return ""
    try:
        # 四舍五入（正好一半时往远离 0 的方向进），和浏览器里的 Math.round / toFixed 一致；
        # Python 自带的 format 在正好一半时取偶数（152.5 → 152），会和手机抽屉里实时算的 153 对不上
        number = float(value)
        if not math.isfinite(number):
            return str(value)
        text = str(Decimal(number).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))
    except (TypeError, ValueError, ArithmeticError):
        return str(value)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def fmt_localtime(dt, fmt: str = "%m-%d %H:%M") -> str:
    """数据库里的 UTC 时间 → 本地时间文本。"""
    if dt is None or isinstance(dt, Undefined):
        return ""
    return to_local(dt).strftime(fmt)


def fmt_duration(minutes, compact: bool = False, signed: bool = False) -> str:
    """全站统一的时长写法。完整：「30 分钟」「1 小时」「1 小时 30 分」；
    紧凑（窄位置、大数字卡）：「30min」「1h」「1h30」。signed=True 时带正负号（对比用，0 写成「0 分钟」）。
    空值、0 或负数（不带 signed 时）返回空串。"""
    if minutes is None or minutes == "" or isinstance(minutes, Undefined):
        return ""
    try:
        m = round(float(minutes))
    except (TypeError, ValueError):
        return ""
    sign = ""
    if signed:
        sign = "+" if m > 0 else ("−" if m < 0 else "")
        m = abs(m)
        if m == 0:
            return "0min" if compact else "0 分钟"
    elif m <= 0:
        return ""
    hours, rest = divmod(m, 60)
    if compact:
        text = f"{m}min" if m < 60 else (f"{hours}h{rest:02d}" if rest else f"{hours}h")
    elif m < 60:
        text = f"{m} 分钟"
    else:
        text = f"{hours} 小时 {rest} 分" if rest else f"{hours} 小时"
    return sign + text


def fmt_duration_short(minutes) -> str:
    """紧凑时长（旧名字，保留给老调用）：95 → '1h35'，120 → '2h'，45 → '45min'。"""
    return fmt_duration(minutes, compact=True)


templates.env.filters["num"] = fmt_num
templates.env.filters["portion_dict"] = lambda p: {"label": p.label, "grams": p.grams}
templates.env.filters["localtime"] = fmt_localtime
templates.env.filters["weekday"] = weekday_cn
templates.env.filters["dur_short"] = fmt_duration_short
templates.env.filters["dur"] = fmt_duration
templates.env.filters["md"] = md_text
templates.env.filters["mdt"] = md_time_text
templates.env.globals.update(
    app_version=__version__,
    # 检查更新（任务 062）：红点只读缓存文件，不联网
    update_available=update_check.update_available,
    repo_url=update_check.REPO_URL,
    app_name=APP_NAME,
    nav_icons=NAV_ICONS,
    nav_items=NAV_ITEMS,
    folder_tabs=FOLDER_TABS,
    folder_tab_short=FOLDER_TAB_SHORT,
    notify_brands=NOTIFY_BRANDS,
    # 手机底部导航放不下 8 个长名字，这里给出简称（电脑侧栏仍用全称）
    nav_short={"/reports": "回顾", "/plans": "计划"},
    nav_active=nav_active,
    mobile_nav_active=mobile_nav_active,
    current_default_meal=current_default_meal,
    tz_offset_minutes=tz_offset_minutes,
    meal_labels=diary_service.MEAL_LABELS,
    current_today=today_local,
    day_start_hour=day_start_hour,
    day_hint=day_hint,
    is_llm_ready=is_llm_ready,
    quick_water_ml=quick_water_ml,
    shell_for=shell_for,
    day_title=day_title,
    food_label=food_label,
    state_labels=STATE_LABELS,
    source_labels=SOURCE_LABELS,
    food_categories=FOOD_CATEGORIES,
    # 静态资源地址后缀：每次启动变化，避免更新后浏览器还用旧缓存
    asset_v=str(int(time.time())),
)


def render(request: Request, name: str, status_code: int = 200, **context) -> HTMLResponse:
    context.setdefault("app_mode", is_app_mode())
    return templates.TemplateResponse(request, name, context, status_code=status_code)
