# 第三方组件 / Third-party notices

本项目自身以 MIT 许可证发布（见 [LICENSE](LICENSE)）。仓库里随附了下面这些第三方文件，各自遵循原许可证：

| 组件 | 位置 | 许可证 |
|---|---|---|
| [Chart.js](https://www.chartjs.org/) 4.4.7 | `app/static/vendor/chart.umd.min.js` | MIT |
| [htmx](https://htmx.org/) 2.0.4 | `app/static/vendor/htmx.min.js` | Zero-Clause BSD |
| [Pico CSS](https://picocss.com/) 2.0.6 | `app/static/vendor/pico.min.css` | MIT |
| [Nunito](https://github.com/googlefonts/nunito) 字体（拉丁子集） | `app/static/fonts/nunito-latin.woff2` | SIL Open Font License 1.1，全文见 `app/static/fonts/Nunito-OFL.txt` |
| Gradle Wrapper | `android/gradle/wrapper/` | Apache License 2.0 |

运行时通过 pip / Gradle 安装、没有随仓库附带的依赖（Starlette、Uvicorn、SQLAlchemy、Alembic、Jinja2、httpx、argon2-cffi、openpyxl，Android 端的 Chaquopy、AndroidX 等）遵循各自的许可证，版本见 `requirements.txt` 和 `android/` 下的 Gradle 配置。

运动消耗用到的 MET 数值参考 Compendium of Physical Activities（2011），跑步机走 / 跑用 ACSM 代谢公式，基础代谢用 Mifflin-St Jeor 公式。
