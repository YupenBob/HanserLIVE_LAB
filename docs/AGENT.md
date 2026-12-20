# 直播自动归档 Agent（systemd 服务）

常驻服务 `hanser-live-agent.service` 运行 `tools/hanser_agent.py`，每 30 秒一个 tick（长任务按顺序执行，间隔按时间戳节流）：

| 检查 | 周期 | 说明 |
|---|---|---|
| B 站官方"直播回放"系列（mid 11073 / series 407852） | 5 分钟 | 发现新日期 → 展开分 P → 建档 → MP3/MP4 队列 |
| B 站直播间 48743 状态 | 2 分钟 | 只记录开/下播；下播后立即再查一次系列 |
| 2550505 站点（getdate） | 10 分钟 | 新日期入库；stub 行被站点正式行替换 |
| 人工转录刷新 | 6 小时 | 最近 60 天 + 空内容行轮转（每次 12 条，每行为 3 个站点请求） |
| MP3 → 有道 | 队列 | `hanser直播回放_MP3` 专栏，`<date>.mp3`，`mp3lib.upload_file` |
| 有道 ASR | 提交即刻 / 轮询 5 分钟 | `ydc_asr.py submit/poll/fetch --dates`（用 YoudaoCloud venv） |
| MP4 → 夸克 | 队列 | 最高清晰度，逐 P 构建→上传→校验，`/Quark/hanser直播回放_MP4/` |
| transcript DB | 有日期变化时增量 | `build_transcript_db.py --dates ...`；每晚全量 |
| bili_index 全量刷新 | 每天 | `bili_search.py --build-index` |
| git commit + push | 有输出变更时 | 只暂存 `output/`、`data/dates.json`、`data/asr/tasks.json`、`data/transcript_db/`、`data/transcript_db_stats.json` |

## 命令

```bash
# 看状态
python3 tools/hanser_agent.py --status
tail -n 50 logs/agent.log
cat logs/agent_state.json

# 单轮 / 演练（dry-run 不写任何文件与 git）
python3 tools/hanser_agent.py --once --dry-run
python3 tools/hanser_agent.py --once --only-date 2026-12-18
python3 tools/hanser_agent.py --once --only-date 2026-12-18 --no-push
python3 tools/hanser_agent.py --once --skip-mp4 --no-push

# 服务
sudo systemctl status hanser-live-agent
sudo systemctl restart hanser-live-agent
sudo journalctl -u hanser-live-agent -n 50
```

## 数据/状态

- `data/agent/agent.db`：agent 自己的日期状态（发现时间、parts、ASR 提交记录、错误），本地不入 git。
- `data/mp3/jobs.db`、`data/mp4/jobs.db`、`output/asr/*.lrc`、`data/asr/tasks.json`：既有业务状态，agent 直接复用。
- `logs/agent.log`、`logs/agent_state.json`：日志与心跳（不入 git）。
- 重试策略：B 站/站点/有道失败在下一 tick 重试；MP3/MP4 失败到 5 次后该日期标记 `failed` 并停止自动重试（日志可见）；ASR 提交最多 3 次（间隔 1 小时）。
- git：冲突时 `fetch + rebase`；rebase 失败会中止并停在该 tick（不 force push），下轮重试。
- 安全开关：磁盘 < 15GB 暂停 MP4；有道额度 > 900GiB 暂停 MP3；夸克总量 > 3.85TiB 暂停 MP4。

## 与旧 cron 的关系（部署后）

- `@reboot scout.py` 与 `04:17 monthly_update.py --apply --commit` 已由本服务替代并移除（`tools/scout.py` 保留未删）。
- `ydc-personal` 的 06:17 cron 仍保留：它把官方回放传到有道「hanser直播回放」文件夹（听歌库，另一套）；本服务负责 ASR 专栏 `hanser直播回放_MP3`。
