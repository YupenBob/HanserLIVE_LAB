# MP3 归档验收报告

**完成时间**：2026-12-13 18:11（UTC）
**目标**：把 hanser 官方回放 / 斗鱼原始档 / 通过校验的粉丝档转成 MP3，上传到有道云盘专辑 `hanser直播回放_MP3`，并内嵌可跳转索引。

## 一、结果

| 指标 | 数值 |
|---|---|
| 上传并验证 | **858 / 858 场，0 失败** |
| 官方 B站 | 498 场 |
| 斗鱼原始档 | 129 场 |
| 粉丝校验档 | 231 场 |
| 总时长 | **2290.8 小时** |
| 总体积 | **90.1 GB**（平均 105 MB/场） |
| 云端缺失 | 0（`verify` 对账：858 存在 / 0 缺失） |
| 编码 | MP3 96kbps 单声道 44.1kHz（libshine；超 180MB 自动降 64/48/32k） |

按年份：2017:22 · 2018:75 · 2019:64 · 2020:127 · 2021:105 · 2022:139 · 2023:164 · 2024:117 · 2025:25 · 2026:20。

## 二、粉丝档校验（回答「第三方是否删减」）

对 425 个官方/斗鱼未覆盖的日期逐一比对时长（基准：站点起止时间 → 另一粉丝源 → 589P 分 P → 歌单跨度+10 分钟）：

| 判定 | 数量 | 处理 |
|---|---|---|
| complete（真实且未裁切） | **231** | 收录 |
| partial（有裁切） | 17 | 排除 |
| clip（切片/精剪） | 43 | 排除 |
| dead（视频已删/取不到） | 81 | 排除 |
| no_candidate（无候选链接） | 38 | 排除 |
| unverifiable（无基准） | 12 | 排除 |
| suspect（时长异常） | 3 | 排除 |

判定明细：`data/fan_verify.json`；脚本 `tools/fan_verify.py`。

## 三、交付物

| 文件 | 说明 |
|---|---|
| `output/mp3_catalog.json` | 858 场：日期、标题、来源、时长、大小、直链、歌单锚点、转录锚点 |
| `output/player.html` | 单页播放器：搜索（日期/标题/歌名/台词）、歌单点击跳转、10 分钟分段跳转 |
| 有道专辑 `hanser直播回放_MP3` | 858 个 mp3，每个内嵌 ID3 `hanser_index`（10 分钟字节区间 + 歌单 + 转录锚点） |

## 四、实现要点

- **下载**：B站 DASH 音频（无 DASH 的 2017 老视频回退 `durl`）；B站 CDN 只认有界 Range，按 4MB 分片 + 镜像轮换 + 超时重试。
- **编码**：`libshine`（比 lame 快 1.86×），96k 单声道；超 200MB 上限时按 96→64→48→32k 阶梯降码率。
- **索引**：CBR 字节偏移表，`byte = t × bytes_per_sec`；网页用 HTTP Range 秒开跳转。
- **调度**：SQLite 任务库 + HTTP claim；三节点 worker（amd 2 / local 多进程 / twr 因 Python 3.6 未用）；本地中转后上传有道。
- **可靠性**：租约 30 分钟 + 心跳、失败重试 3 次、同名上传幂等、pidfile 看门狗、残留分片清理。

## 五、踩过的坑

1. yt-dlp 对 B站 412，改走 `playurl` API。
2. B站 CDN 对 `Range: bytes=0-` 返回 403，必须用有界分片。
3. 2017 老视频没有 DASH，需回退 `durl`。
4. 有道只接受 `.mp3/.lrc/.mp4`，`.json/.m3u8` 会被改名拒绝 → 索引改为 ID3 内嵌，播放器索引托管在本地 Web。
5. 有道同名上传返回 `code=0/status=1`，需按「已存在」幂等处理。
6. 超 200MB 需降码率，否则上传被拒（`文件大小超200M`）。
7. twr 的 Python 3.6 不支持 `from __future__ import annotations`，未参与。

## 六、有道云 ASR 转写（已完成）

接口：`POST /cloud/file/subtitle/make`（`articleKey, columnKey, langType=zh-CHS, translate=0`），异步产出 LRC + 逐句 `startTs/endTs`（毫秒）。

| 指标 | 数值 |
|---|---|
| 转写文件 | **858 / 858**（853 有文本，5 条空） |
| 文本量 | **98.1 MB / 约 85 万句** |
| ≤4 小时文件 | 745 条提交，744 成功；560 条因批量过载返回空，经小波次重跑恢复 555 条 |
| >4 小时文件 | 113 条，切成 2–3 段（<3.75h）上传临时专辑转写，再按时间轴合并 |
| 空结果 | 5 条（2023-01-11 / 01-25 / 02-06 / 02-08 / 02-17，疑为纯音乐/无人声场） |
| 产物 | `output/asr/<date>.lrc`（`[mm:ss]` 文本）+ `<date>.json`（原始 subtitleList，本地保留）；长场合并字幕仅本地保留（`batchUploadLRC` 返回成功但云端 `lrcStatus` 未更新、`subtitle/detail` 仍为空，判断该接口对已有 ASR 记录的文章不生效） |

限制与坑：

1. **上限约 4 小时**：4.24h 失败、3.76h 成功；
2. **并发过高会静默返回空**：745 条同时提交仅 25% 有文本，必须小波次（20 条/波）；
3. 语言必须显式 `zh-CHS`（`audioLang` 不参与，默认 en 会出垃圾）；
4. 无计费字段，但配额不透明；未触发配额失败；
5. 识别有错字、断句与空格（「上 好 呀」），适合检索定位，不适合直接当字幕。

播放器已接入：选中场次后按需加载 `asr/<date>.lrc`，台词可点击跳转。

## 七、复现

```bash
python3 tools/mp3_archive.py plan
python3 tools/mp3_archive.py serve --port 8765
python3 tools/mp3_archive.py work --server http://127.0.0.1:8765 --node local --workers 2
python3 tools/mp3_archive.py status
python3 tools/mp3_archive.py verify
python3 tools/mp3_archive.py catalog
```
