# GitHub Actions 分担下载（私有仓库）

- 仓库：`YupenBob/hanser-replay-mp4`（private）
- 触发：`gh workflow run offload.yml -R YupenBob/hanser-replay-mp4 -f dates=YYYY-MM-DD[,..]` 或 `-f start= -f end= -f limit= -f shard= -f shards=`
- 流程：runner 下载 B 站最高可用清晰度（1080P / 斗鱼 480P）→ ffmpeg 合并 MP4 → 10MiB 分片上传 OpenList → Quark `/Quark/hanser直播回放_MP4/`；已存在的分 P 自动跳过。
- Secrets（均不在仓库内）：`BILI_COOKIES_JSON`、`OPENLIST_URL`（`https://olhanser.xsanye.cn`）、`OPENLIST_ADMIN_USER/PASSWORD`、`HANSER_PROXY_KEY`。
- OpenList 公网入口原本有 SSO/301，所以新起了 cloudflared tunnel `hanser-ol` → `olhanser.xsanye.cn` → 本机 `ol_proxy.py`（127.0.0.1:5250，校验 `X-Hanser-Key`）→ OpenList 5244。proxy 与 cloudflared 目前在后台运行（未做 systemd）。
- 实测：`2026-10-07`（官方 2P）成功，`_p1.mp4` 1,363,455,216 B + `_p2.mp4` 844,081,635 B。耗时 17:10:11→17:48:15（约 38 分钟）：
  - 第 1 部分：下载+合并 20 分钟（约 1.1 MB/s，B 站 → GitHub 美国机房较慢），上传 2m47s（约 8 MB/s）
  - 第 2 部分：下载+合并约 13 分钟，上传 2m24s（约 5.8 MB/s）
  - 单 runner 有效约 **3.4 GB/h**；本地 6 路约 22–30 GB/h
- 结论：通道可用；但 Actions 下载 B 站慢，且上传仍经本机 OpenList→夸克（共享本地上行）。作为**辅助**可行（多 runner 并行可增加下载侧并行度）；要大幅提速需让 runner **直连夸克上传**（需夸克 cookie + 直传 API）或换国内节点负载。
- 本地 `data/mp4/jobs.db` 已把 2026-10-07 标为 verified，避免重复下载；本地 worker 新增"远端文件已在则直接标 verified"预检查。
- 注意：GitHub AUP 不鼓励把 Actions 当批量下载代理，建议小规模辅助。

## 最终状态（2026-12-20）

- 4 个仓库（hanser-replay-mp4 / -2 / -3 / -4）全部任务结束；直连方案为：runner 内启动官方 OpenList v4.2.10 + 最小化 data.db secret（`OL_DB_GZ_B64`，仅 admin+Quark 存储），worker 直接上传夸克，不再经过本机上行。
- 免费账户并发上限 20 job（账号级，多仓库只排队不扩容）。
- 仓库待用户删除（gh token 缺 delete_repo scope）；cloudflared tunnel hanser-ol 已删除；olhanser.xsanye.cn 的 CNAME 需在 Cloudflare 面板清理。
- 最终结果见 `research/MP4_ARCHIVE_FINAL.md`。
