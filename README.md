# 牛津特殊天象播报

GitHub Actions 定时运行，ntfy 推送到 iPhone。阈值都在 `config.yaml`。

| 任务 | 频率 | 行为 |
|---|---|---|
| 每日天象 `daily.yml` | 每天 7:37 触发，等到 8:00（伦敦时间，自动夏令时）；9:23 备用 | 只推送特别的天象（`special_only: true`），没有就不发；同一天象无明显变化不重复。改为 `false` 则每 3 天完整汇报一次 |
| 极光监测 `aurora.yml` | 每 10 分钟；活跃时在同一次运行内每 5 分钟复查 | 天黑且达到阈值立即提醒 |

## 暂停 / 恢复
Actions → 左侧选工作流 → 右上角 `···` → Disable workflow / Enable workflow。

## 改频率
- 汇报间隔、时刻：`config.yaml` 的 `report_every_days`、`report_hour_local`。改时刻时，也要把 `daily.yml` 的第一条 cron 改到新时刻前约 20 分钟。
- 极光：`aurora.yml` 的 cron。最短 5 分钟；AuroraWatch 约每 3 分钟更新。

## 改阈值
直接在 GitHub 网页编辑 `config.yaml` 并提交。常用项：`glow.report_score`、`glow.fire_score`、`aurora.amber_min_kp`、`stars.max_cloud`、`rare_score`。

## 手动运行
Actions → 每日天象 → Run workflow：`test` 发测试播报（不影响去重）；`report` 立即正式汇报；`auto` 按规则。

## Secrets
Settings → Secrets and variables → Actions：
`NTFY_TOPIC`（必需）、`NTFY_TOKEN`、`SUNSETHUE_API_KEY`（可选）、`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`（可选替代；仅在未设 `NTFY_TOPIC` 时使用）。

## 局限
- GitHub 定时任务可能延迟，繁忙时可能被丢弃，因此极光提醒不是真正的实时。
- 公开仓库 60 天无活动会停用定时任务；每日任务会提交一次状态文件，以保持活动。
- 朝晚霞的自算评分是经验公式，未经实测校准。象限仪座等流星雨的数量是粗估。
- 下雪需至少 2 个气象模式同时支持才提醒，只报 3 天内；厘米数是新雪量，不等于积雪深度。改用备用天气源时没有降雪数据。
- 雾凇、云海没有专门预报，只在多个模式同时支持时报雾，把握偏低。云海、平流雾不单独判定。
- ntfy 主题名等同密码，知道的人都能读到推送。

## 数据来源与致谢
- 天气：[Open-Meteo](https://open-meteo.com/)（CC BY 4.0，免费 API 限非商业用途）。API 额度按 IP 计算，云端共享 IP 可能被他人用尽；届时自动改读其官方 [AWS 开放数据](https://github.com/open-meteo/open-data)
- 极光状态由 [AuroraWatch UK](https://aurorawatch.lancs.ac.uk/)（兰卡斯特大学）产生；限非商业用途；本项目与其无隶属关系，也未获其背书
- Kp：[NOAA SWPC](https://www.swpc.noaa.gov/)
- 朝晚霞：[Sunsethue](https://sunsethue.com/)（个人非商业用途）
- 流星雨：国际流星组织 [IMO](https://www.imo.net/) 工作列表参数，经 Stellarium 转录
- 彗星：[COBS](https://cobs.si/)、[JPL Horizons](https://ssd.jpl.nasa.gov/horizons/)
- 天文计算：[Skyfield](https://rhodesmill.org/skyfield/) + JPL DE421

## 本地测试
`pip install -r requirements.txt pytest && python -m pytest -q`；`DRY_RUN=1 python -m skywatch.daily --test` 只打印不推送。
