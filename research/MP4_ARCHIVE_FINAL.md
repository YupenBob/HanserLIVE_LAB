# MP4 归档完成报告（2026-12-20 00:30 UTC）

## 结果

- **879 / 879 场全部完成并校验**；Quark 目标目录 `/Quark/hanser直播回放_MP4/`
- **1123 个 MP4 文件，1,650.2 GB（1.65 TB / 1536.9 GiB）**
- 命名：单 P 为 `<date>.mp4`，多 P 为 `<date>_pN.mp4`
- 最终校验：`python3 tools/mp4_archive.py verify` → `verified 879 bad 0`；按 Quark 目录逐场核对，**0 缺失、0 大小不符**
- 清理重复：发现 6 个并发上传产生的 `(...)(1).mp4` 副本（约 14.5GB），已核对后从 Quark 删除

## 分来源 / 清晰度

| 来源 | 场次 | 大小 |
|---|---|---|
| official（B站官方） | 498 | 998.4 GB |
| fan（粉丝存档） | 252 | 440.6 GB |
| douyu（斗鱼 480P） | 129 | 211.1 GB |

quality id：80（1080P）423 场、64（720P）179 场、0（斗鱼）129 场、None 95 场（Actions 直传回写时 survey 无记录）、32（480P）52 场、16（360P）1 场。
日期范围：2017-08-03 ~ 2026-11-30。

## 产出物

- `output/mp4_catalog.json`（879 行：date/source/quality/height/mp4_size/files/status/error）
- `data/mp4/jobs.db`（任务库，879 场全部 verified）
- 历史报告：`research/MP4_SURVEY.md`、`research/MAX_RESOLUTION.md`、`research/QUARK_UPLOAD.md`、`research/GITHUB_ACTIONS_OFFLOAD.md`

## 基础设施收尾

- 本地 6 路 worker 已停止；`/var/tmp/mp4work` 已清空
- crontab 中 `mp4_watchdog.sh` 行已删除
- 每 30 分钟的定时汇报任务已删除
- GitHub Actions 4 个仓库（hanser-replay-mp4 / -2 / -3 / -4）任务全部结束；**仓库本身尚未删除**：当前 gh token 缺少 `delete_repo` scope，需执行 `gh auth refresh -h github.com -s delete_repo` 后再 `gh repo delete <repo> --yes`，或在 GitHub 设置里删除
- cloudflared tunnel `hanser-ol` 已删除，`tools/ol_proxy.py` 已停止；DNS 记录 `olhanser.xsanye.cn` 的 CNAME 仍指向已删隧道（无法用现有凭据删除），建议在 Cloudflare 面板删除该记录
