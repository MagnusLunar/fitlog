# 热量账本（fitlog）

一个自己记饮食、体重、运动的应用：**安卓手机 APP** 和 **电脑版（Docker 自托管）** 用同一套界面。数据只存在你自己的设备上，没有账号、没有服务器、没有广告。可以接入任意兼容 OpenAI 接口的大模型（DeepSeek、通义千问、本地 Ollama 等），让 AI 帮你估算食物、解析一句话记录、看营养成分表、写周报月报。

> **English summary** — fitlog is a self-hosted calorie, weight and workout tracker with a Chinese UI. It ships as an Android app (Python backend bundled with Chaquopy, everything stored on the phone) and as a Docker web app for desktop. Numbers are always computed by deterministic code; an optional OpenAI-compatible LLM only parses free text, estimates unknown foods, reads nutrition-label photos and writes summaries — and every AI suggestion must be confirmed before it is saved. MIT licensed.

![手机版截图](docs/screenshots/phone.png)

## 特点

- **数字由程序算，AI 只负责「理解」和「分析」。** 热量、营养素、运动消耗、趋势全部是确定性代码算的，公式和单元测试都在 `app/core/`。
- **AI 先提议，你确认后才入库。** AI 估算的食物、从一句话里解析出的条目、拍照识别的饭菜和营养成分表，都先显示出来给你改，点确认才保存。
- **不配置 AI 也能完整使用**（按「名称 克数」录入、手动建食物）。
- **数据在你手里。** 手机版存在 APP 自己的目录里，可以每周自动备份到「下载」文件夹；电脑版是 `data/` 目录下的一个 SQLite 文件。随时可以导出 CSV / JSON。

## 功能一览

| 模块 | 能做什么 |
|---|---|
| 首页 | 今天吃了多少、运动消耗、缺口，三大营养素、饮水、钠；一周热量小圆环；体重、摄入、能量差、运动、围度的趋势图 |
| 饮食 | 一行输入多项快速记录（`鸡胸肉 150g，米饭 210`）；逐条搜索添加；六个餐次拖动调整；复制前一天；食物库（内置约 590 种常见食物，含约 240 种家常菜；分类、收藏、常用份量、生 / 熟）；自制菜谱按熟重算营养；拍照记一餐或拍营养成分表，AI 自动判断（先称重再拍更准）|
| 体重 | 每天一条，7 日均值；围度记录；体成分（海军公式体脂率、瘦体重、标准化 FFMI、BMI、腰高比、腰臀比）；手动记录体脂率；减重计划和预计达标日期 |
| 运动 | 按动作和组记录训练（约 230 个内置动作）；训练日模板一键带入上次的组；单项运动按 MET 估算或直接填手表的 kcal；训练评估（估算 1RM、个人纪录、各肌群每周组数、负荷和平衡提示） |
| 计划 | 次数计划（如每周练 3 次）和饮水计划，落后时提醒；手机上用系统通知 |
| 周期回顾 | 按周、按月看汇总和图表，和上一期同期对比 |
| AI 总结 | 每日、每周、每月总结和训练评估；AI 只读程序算好的数据，可以提出参数修改建议，你点「采用」才生效 |
| 设置 | 个人资料、目标（可按体重自动推荐）、AI 接口、运动消耗参数（可按历史校准）、导出与备份、检查更新 |

内置食物的营养值参考《中国食物成分表》和美国农业部 FoodData Central 的常见数值，菜肴、饮料、零食按常见做法或典型产品估算，仅供参考。带骨、带壳、带皮核的一律按可食部分（去骨去壳后的净重），备注里写了可食比例，带骨称重的乘上比例换算。都可以在食物库里改，改过营养值的会变成「手动录入」。

## 安装

### 安卓手机

1. 到 [Releases](https://github.com/MagnusLunar/fitlog/releases) 下载最新的 `fitlog-x.y.z.apk`，在手机上安装（需要允许「安装未知来源应用」）。
2. 打开就能用：Python 后端和数据库都跑在手机里，不需要电脑、不需要联网（只有用 AI 功能时才联网）。
3. 要求：Android 10 及以上，64 位 ARM（arm64-v8a）手机，近几年的主流机型都可以。

升级：0.3.3 起在 **设置 → 通用 → 检查更新** 里就能下载并安装新版本（先自动备份数据到「下载/热量账本」，下载后核对 SHA-256，再由系统弹窗确认安装）。也可以手动下载新的 apk 覆盖安装，数据保留。

### 电脑（Docker）

需要 Docker 和 Docker Compose v2.24 或更高。

```powershell
git clone https://github.com/MagnusLunar/fitlog.git
cd fitlog
Copy-Item .env.example .env      # 可选：改时区、预填 AI 配置、换 pip 源
docker compose up -d --build
```

浏览器打开 <http://localhost:8090>，第一次会让你设置登录密码。时区默认 `Asia/Shanghai`，在 `.env` 的 `TZ` 里改。

手机浏览器访问、Tailscale 远程访问、备份恢复等见 [使用说明](docs/使用说明.md)。

## 第一次使用

1. **设置 → 个人资料**：性别、出生年份、身高、活动水平（按不含训练的日常活动选，训练会单独记录）。
2. **体重** 页记一次体重。
3. **设置 → 目标**：点「按体重自动推荐」，确认后保存；想按期限减重的在「减重计划」里填目标日期或每周减重。
4. （可选）**设置 → AI 模型**：填 Base URL 和 API Key，点「连接」获取模型列表并选一个，再点「测试连接」。拍营养成分表需要支持识图的模型。

## AI 和隐私

- AI 功能全部是点了才调用，调用的是你自己填的接口；不填就不会向任何 AI 服务发请求。
- 检查更新：打开应用时每天最多一次向 GitHub（api.github.com）查询最新版本号，点「检查更新」时再查一次。请求里没有任何个人数据。
- 发给 AI 的只有这次需要的内容（要估算的食物名、你输入的那句话、成分表照片，或程序汇总好的统计数字），不含登录密码和 API Key。
- 日志只记录用途、模型、耗时和错误类型，不记录密钥和内容。
- API Key 存在本机数据库里。导出的 CSV / JSON 不包含它；数据库备份文件（.db）里有，请妥善保管。

## 计算方法

| 项目 | 方法 |
|---|---|
| 基础代谢 | Mifflin-St Jeor 公式；有体脂率时可用 Katch-McArdle，也可以手动填写 |
| 估算总消耗 | 基础代谢 × 活动系数 + 当天运动消耗 |
| 实测总消耗（自适应 TDEE） | 最近 28 天平均摄入 − 体重回归斜率 × 7700 |
| 运动消耗 | MET × 体重 × 时长；按组训练按次数、组间休息、强度分档和 RPE 估算用时和 MET；跑步机走 / 跑用 ACSM 公式 |
| 估算 1RM | Epley 公式 |

完整公式表见 [使用说明 · 计算方法](docs/使用说明.md#计算方法)。

## 开发

后端是 Python 3.12+（Starlette + SQLAlchemy + Alembic + Jinja2 + HTMX），没有前端构建步骤；安卓端是一个 Kotlin WebView 壳，用 Chaquopy 把同一份 Python 代码打进 APK。

```powershell
# 本机运行（不用 Docker）
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
$env:DATA_DIR = "$PWD\data"; .venv\Scripts\python -m uvicorn app.main:app --port 8090

# 测试：每个测试文件一个进程并行跑，最后汇总
.venv\Scripts\python scripts/run_tests_parallel.py
```

- 测试用临时数据目录，不影响真实数据。
- 数据库结构升级在启动时自动完成（`migrations/`）。
- 构建 APK 见 [android/README.md](android/README.md)（正式签名要用你自己生成的钥匙）。

```
app/
  core/       纯计算（营养、菜谱、能量、运动消耗、趋势、解析、匹配）
  services/   业务逻辑
  llm/        AI 调用（OpenAI 兼容接口，结构化输出逐级降级）
  routers/    页面与接口
  templates/  页面模板（Jinja2 + HTMX）
  static/     样式、脚本、内置前端库
  seed/       内置动作库
android/      安卓壳（Kotlin + Chaquopy）
migrations/   数据库迁移（Alembic）
scripts/      并行测试脚本和几个数据维护脚本（默认只预览，加 --apply 才写入）
tests/        测试
```

## 许可证

[MIT](LICENSE)。随附的第三方文件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本应用的热量和运动消耗都是估算值，不能代替医生或营养师的建议。
