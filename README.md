# hanser 直播记录完整档案

把 [毛怪俱乐部 · 直播记录](https://song.2550505.com/livestreams) 的全部历史直播整理成结构化档案：每场的**歌单**、**文本转录**、**录播链接**，并尽可能补齐 B 站 / 斗鱼 / 优酷的回放地址。

- 数据源：song.2550505.com（后端接口 `2550505.com/song`）+ B 站检索 + 斗鱼视频站 + 优酷
- 覆盖：**1040 场直播**，2017-07-18 ～ 2026-12-24
- 记录时间：见 `archive.json` 的 `generated_at`
- 自动更新：systemd 服务 `hanser-live-agent`（B 站新回放 + 2550505 新场次/人工转录 → 有道 MP3/ASR + 夸克 MP4 + 本地资料 + git），说明见 [docs/AGENT.md](docs/AGENT.md)

> **重要声明（请先读）**
> 1. 本仓库是**粉丝向资料整理**，**不得用于任何商业用途或非法用途**。
> 2. 转录、歌单、录播链接的**版权归原站点（hanserLIVE 弹幕组）及对应 UP 主 / 平台所有**，本仓库只做索引与格式整理，**不存储任何视频、音频文件**。
> 3. 如权利人认为内容侵权，请在本仓库开 Issue 联系，核实后**将在 48 小时内删除**相关内容。
> 4. 录播链接均指向原平台，播放/下载请遵守对应平台的用户协议。

## 数据总览

| 指标 | 数值 |
|---|---|
| 直播场次 | **1040 场**（2017:50 / 2018:128 / 2019:140 / 2020:136 / 2021:109 / 2022:141 / 2023:165 / 2024:123 / 2025:26 / 2026:22） |
| 有歌单 | 837 场（**7427 首歌**，含曲名 / 原唱 / 演唱时间点） |
| 有文本转录 | 610 场（约 **311 万字**） |
| 有录播链接 | **1005 场（96.6%）**：站点登记 824 + B 站检索补全 181 |
| 转录 + 歌单都有 | 439 场 |
| 未找到录播 | 35 场（其中 8 场确认当天未开播） |

## 快速上手

**只想查某一天** → 打开 `output/by_year/YYYY.md`，按年份倒序排列，每场含时间、歌单、转录链接。
**想在 Excel 里筛选** → `output/hanser直播记录档案.xlsx`（5 个工作表）或 `output/hanser直播记录总表.csv`（UTF-8 BOM）。
**想读某场转录** → `output/transcripts/YYYY-MM-DD.md`。
**想批量分析** → `output/archive.json`（一行一场，含全部字段）。

详见 [docs/使用指南.md](docs/使用指南.md)。

## 文件结构

```
output/                          ← 交付物（可直接用）
├── hanser直播记录档案.xlsx       主表：总表 / 歌单明细 / 转录索引 / 统计 / 无录播场次
├── hanser直播记录_完整档案.md    文字版全档案
├── by_year/2017.md … 2026.md    按年份拆分
├── transcripts/YYYY-MM-DD.md    606 份直播转录全文
├── hanser直播记录总表.csv        UTF-8 BOM，Excel 直接打开
├── 合集独有场次_站点漏记.csv      站点没收录、但 B 站合集里有的 21 场
└── archive.json                 机器可读完整数据

data/                            ← 抓取与匹配数据
├── dates.json                   全部场次日期 + 已探测月份
└── bili_matches.json            B 站匹配结果（含候选与证据）

research/                        ← 检索过程与证据（可复核）
├── REPLAY_SEARCH_REPORT.md      回放检索总报告
├── bili_notes.md                B 站匹配方法论
└── round2_*.json / round3_*.json 各轮全网检索证据

tools/                           ← 可复用工具
├── monthly_update.py            月度增量更新（抓新场次 → 匹配 → 重建 → 提交）
├── bili_search.py               B 站录播检索 / 匹配器
└── .cache/bili_index.json       B 站候选目录缓存（1600+ 条）

docs/                            ← 说明文档
build_outputs.py                 由 archive.json 生成全部交付物
```

## 更新机制

- **实时探子**：常驻进程每 15s 查站点、每 90s 查 B 站，新场次一出现立刻更新（日志 `logs/scout.log`）
- **每日兜底**：cron 每天 04:17 UTC 全量增量更新

每天自动更新（系统 cron；服务器时钟为 UTC，04:17 UTC = 北京时间 12:17）：

```bash
17 4 * * * cd /home/ubuntu/HanserLIVE_SUPERLIB && flock -n /tmp/hanser_update.lock \
  /usr/bin/python3 tools/monthly_update.py --apply --commit >> logs/update.log 2>&1
```

手动更新：

```bash
python3 tools/monthly_update.py              # 只看有没有新场次
python3 tools/monthly_update.py --apply      # 写入并重建交付物
python3 tools/monthly_update.py --apply --commit
```

详见 [docs/更新与维护.md](docs/更新与维护.md)。

## 已知限制

1. 2017-07～2019 上半年部分场次站点只存了歌单，没有标题 / 起止时间 / 转录。
2. **2017-07-18 ～ 2017-10-07 的 12 场** 早于任何粉丝录播体系（589P 合集起于 2017-10-24、Rayzggz 起于 2017-10-29），全网无完整存档。
3. 2018-04-23 等场次因版权（一起看番剧）未能过审，官方明确无档。
4. 斗鱼原生回放 `v.douyu.com` 的早期视频已被平台逐条删除，现存可用链接多为 B 站转载。
5. 站点转录最早从 2020 年开始，2017～2019 的场次只有歌单。
6. 部分 B 站链接为多 P 合集，必须带 `?p=N` 才能定位到正确分 P。


## 音频归档（MP3 → 有道云盘）

把官方回放 / 斗鱼原始档 / 通过校验的粉丝档转成 **96kbps 单声道 MP3**，上传到有道云盘专辑 `hanser直播回放_MP3`。**已完成 879 场 / 2694.7 小时 / 111.6GB，0 失败**（官方 498 + 斗鱼 129 + 校验粉丝 252），详见 [验收报告](output/MP3_ARCHIVE_REPORT.md)，并给每个文件内嵌 ID3 索引（10 分钟分段 + 歌单锚点 + 转录锚点），供网页检索与跳转。

```bash
python3 tools/mp3_archive.py plan          # 建任务库 data/mp3/jobs.db
python3 tools/mp3_archive.py serve         # 协调器（默认 :8765）
python3 tools/mp3_archive.py work --server http://127.0.0.1:8765 --node local --workers 2
python3 tools/mp3_archive.py status
python3 tools/mp3_archive.py catalog       # 生成 output/mp3_catalog.json
```

- 播放器：`output/player.html`（需通过 HTTP 打开，读同目录 `mp3_catalog.json`）。
- 索引格式：ID3 TXXX `hanser_index`，含 `segments`（字节区间）、`songs`、`transcript` 锚点；配合 HTTP Range 可秒级跳转。
- 有道 ASR：`tools/ydc_asr.py`（`status` / `submit --lang zh-CHS` / `poll` / `fetch`），接口为 `POST /cloud/file/subtitle/make`。
- 看门狗：`tools/mp3_watchdog.sh`（cron 每 10 分钟，pidfile 防重复，清理残留分片）。

## 文档索引

- [使用指南](docs/使用指南.md) —— 三种使用方式 + 常见问题
- [数据字典](docs/数据字典.md) —— `archive.json` 每个字段的含义
- [更新与维护](docs/更新与维护.md) —— cron、手动更新、脚本说明
- [免责声明与授权](docs/免责声明与授权.md) —— 协议、第三方版权、下架流程

## 授权协议

- **代码**（`*.py`、`tools/`）：[MIT](LICENSE)
- **整理数据与文档**（`output/`、`data/`、`docs/`）：[CC BY-NC-SA 4.0](LICENSE-DATA)
- **第三方内容**（转录正文、歌单、录播链接）：版权归原站点与 UP 主，**不在本仓库授权范围内**，仅作个人学习交流使用。

## 致谢

数据来自 [hanserLIVE弹幕组 · 毛怪俱乐部](https://song.2550505.com/)；录播来自 B 站 @hanser、@東方延續、@Rayzggz、@hanser的aisaka、@Hanser直播高能精剪、@小笼包包子铺、@南梦小铺 等 UP 主，以及斗鱼、优酷的原始录制者。感谢所有为爱发电的毛怪。
