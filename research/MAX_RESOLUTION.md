# 最高可用清晰度下载：技术结论

- 调研时间：2026-12-15 UTC
- 环境：`/home/ubuntu/HanserLIVE_SUPERLIB`，只读调研，未改动任何既有文件
- 目标：858 场回放 / 约 2290.8 小时，下载为视频，总容量 6TB
- 样本：B 站 4 个官方回放 + 2 个 589P 粉丝档逐个实测；另对 30 个官方、20 个 589P 分 P 做批量抽样；斗鱼 1 条；优酷做匿名播放复现。
- 结论先行：**截至 2026-12-15，本机匿名实际最高只能拿到 480P 视频流；720P/1080P 需要 SESSDATA，1080P+/1080P60 通常还需要大会员 SESSDATA。本次抽样中没有 4K/HDR/杜比。按本仓库 858 场的真实构成（官方 498 + 斗鱼 129 + 粉丝 231）估算，最高可用档全量约 3.1TB；即使把官方全部按 1080P+ 6Mbps 上限算，也约 5.1TB，6TB 可以装下，但余量只剩约 15%。**

---

## 0. 结论速览

| 平台 | 匿名可拿到的最高视频 | 登录后可到 | 会员后可到 | 本次抽样是否见 4K/HDR/杜比 |
|---|---|---|---|---|
| B 站官方回放 | **480P（DASH 实际视频轨）** | 1080P（需 SESSDATA） | 1080P+ / 1080P60（通常需大会员 SESSDATA） | 否 |
| B 站 589P 粉丝档 | **480P（多数）** | 720P/1080P | 抽样未见 1080P+ | 否 |
| 斗鱼 | **480P（标清）** | 未测到更高档 | 未测到 | 否 |
| 优酷 | **不可播（-6004）** | 需登录优酷 | 未测 | 未测 |

三个关键数字：

1. **B 站匿名 `quality` 字段会显示 64（720P），但 `dash.video` 只返回 32/16（480P/360P）——不要被 `quality` 骗了，必须看 `dash.video[].id/height`。**
2. **1080P 最低需要一条有效 `SESSDATA`；1080P+（qn=112）/1080P60（qn=116）通常是大会员权益，普通 SESSDATA 只能到 1080P。**
3. **6TB 对“最高可用档”是够的（按真实构成约 3.1TB），但对“2300 小时全部 1080P+ 6Mbps”不够（约 6.35TB）。推荐按最高可用档下载，同时设 5.0TB 用量红线，超过后剩余场次回退 1080P。**

---

## 1. B 站：匿名 / 登录 / 会员三级能力

### 1.1 测试接口与命令

任务指定接口：

```text
GET https://api.bilibili.com/x/player/wbi/playurl
    ?bvid=<BV号>&cid=<cid>&qn=127&fnval=4048&fourk=1
```

本仓库现成封装（`tools/mp3lib.py` 的 `bili_json` 会自动带 `Referer` 和 `tools/.bili_cookies.json`）：

```bash
cd /home/ubuntu/HanserLIVE_SUPERLIB
python3 - <<'PY'
import sys
sys.path.insert(0, "tools")
import mp3lib

d = mp3lib.bili_json("/x/player/wbi/playurl", {
    "bvid": "BV1MU4y1w7yT",
    "cid": 422120578,
    "qn": 127,
    "fnval": 4048,
    "fourk": 1,
})
data = d["data"]
print("quality =", data.get("quality"))
print("accept_quality =", data.get("accept_quality"))
for v in (data.get("dash") or {}).get("video") or []:
    print(v["id"], v["codecid"], v["bandwidth"], f'{v["width"]}x{v["height"]}')
PY
```

本次还验证了：

- 无 Cookie、仅 `buvid3`、`buvid3+b_nut` 三种请求结果完全一致；
- 手动做 WBI 签名（`w_rid/wts`）与不签名结果一致，**签名不是当前清晰度瓶颈**；
- 请求 `qn=16/32/64/80/112/120/127`，返回的实际视频轨都不超过 480P。

### 1.2 qn 对照表

| qn | 含义 | 权限（B 站现行规则） | 本次样本是否出现 |
|---:|---|---|---|
| 16 | 360P 流畅 | 匿名 | 是 |
| 32 | 480P 标清 | 匿名 | 是 |
| 64 | 720P 高清 | 登录（SESSDATA） | accept 中有，匿名取不到轨 |
| 74 | 720P60 | 登录 | 未见到 |
| 80 | 1080P 高清 | 登录（SESSDATA） | accept 中有，匿名取不到轨 |
| 112 | 1080P+ 高码率 | 通常需大会员 | 官方样本 13/30 有 |
| 116 | 1080P60 高帧率 | 通常需大会员 | 官方样本 1/30 有 |
| 120 | 4K 超清 | 大会员 + `fnval&128` + `fourk=1` | 否 |
| 125 | HDR 真彩色 | 大会员 + `fnval&64` + `qn=125` | 否 |
| 126 | 杜比视界 | 大会员 + `fnval&512` + `qn=126` | 否 |
| 127 | 8K | 大会员 | 否 |

> 说明：`accept_quality` 只是“这条稿件存在哪些清晰度标签”，**不代表当前 Cookie 有权限取到对应视频流**。匿名请求里 `accept_quality` 已经能看到 80/112，但 `dash.video` 仍然只发 480P/360P，这是 B 站的服务端鉴权，不是参数写错。

### 1.3 逐个样本实测

4 个官方回放 + 2 个 589P 粉丝档，均为 `qn=127&fnval=4048&fourk=1`：

| 样本 | 类型 | 时长 | `accept_quality` | 匿名返回 `quality` | DASH 视频轨（id/分辨率） | 480P AVC 带宽 |
|---|---|---:|---|---:|---|---:|
| `BV1MU4y1w7yT`（2021-10-08） | 官方 | 15246s | 80,64,32,16 | 64 | 32=852×480，16=638×360 | 279,680 bps |
| `BV14L411G7pJ`（2021-10-10） | 官方 | 8024s | 80,64,32,16 | 64 | 32=852×480，16=638×360 | 790,426 bps |
| `BV13Bno6KE84`（2026-10-26） | 官方 | 4923s | 80,64,32,16 | 64 | 32=480×852（竖屏），16=360×640 | 336,210 bps |
| `BV1pgsV6gE4u`（2026-11-14） | 官方 | 8621s | 80,64,32,16 | 64 | 32=852×480，16=640×360 | 258,767 bps |
| `BV1Gb4y1k7MX?p=1` | 589P 粉丝 | 3804s | 80,64,32,16 | 64 | 32=852×480，16=640×360 | 789,987 bps |
| `BV1Gb4y1k7MX?p=394` | 589P 粉丝 | 7203s | 64,32,16 | 64 | 32=852×480，16=640×360 | 792,259 bps |

**匿名实际最高：480P（id=32，852×480 或 480×852 竖屏）。** 720P 标签存在，但 DASH 轨不返回；请求 `qn=80/112/120/127` 也只会回落到 64/480P。

批量抽样（同样匿名）：

| 来源 | 样本数 | `accept_quality` 最大值的分布 | 480P AVC 实测带宽 |
|---|---:|---|---|
| 官方回放 | 30 | 112×13，80×14，64×2，116×1 | 中位 311 kbps（109–790） |
| 589P 粉丝档 | 20 | 64×12，32×5，80×3 | 中位 772 kbps（287–793） |

结论：

- **官方回放**：抽样 90% 的稿件最高标签是 1080P 或 1080P+，另有 1 条 1080P60；没有 4K/HDR/杜比。
- **589P 粉丝档**：60% 最高 720P，25% 最高 480P，15% 最高 1080P；抽样中没有 1080P+/1080P60。
- 589P 的老视频 480P 码率反而偏高（中位 772 kbps），官方近年的 480P 更低（中位 311 kbps），所以按“档位”估算时不能只用一个 480P 数字。

### 1.4 codecid / HEVC / AV1 / HDR / 杜比

B 站 DASH 的 `codecid`：

| codecid | 编码 | 本次是否见到 | 备注 |
|---:|---|---|---|
| 7 | H.264 / AVC | 是 | 兼容性最好；同等 480P 下码率不一定最低 |
| 12 | H.265 / HEVC | 是 | 部分稿件比 AVC 小 20–40%，MP4 建议 `-tag:v hvc1` |
| 13 | AV1 | 是 | 2024+ 官方回放常见，码率通常最低；老 589P 多没有 |

实测例子（同一条 480P，来自 `dash.video`）：

- `BV1MU4y1w7yT`：AVC 279,680 / HEVC 364,855 / AV1 351,845 bps；
- `BV13Bno6KE84`：AVC 336,210 / HEVC 250,084 / AV1 207,473 bps；
- `BV1Gb4y1k7MX?p=1`：AVC 789,987 / HEVC 477,786 bps（无 AV1）。

HDR/杜比/4K：

- 所有样本的 `dolby` 都是 `{"type": 0, "audio": null}`；
- `dash.flac` 为空（没有 FLAC 音轨）；
- `accept_quality` 没有 120/125/126/127；
- 因此本次抽样的 50 条 B 站稿件，**没有可用的 HDR、杜比视界、杜比全景声、4K、8K**。最高就是 1080P+ / 1080P60。不能据此断言全部 858 场都没有；全量开工前应再扫一遍 `accept_quality`，若出现 120/125/126 再单独处理。

音频轨：

- 常见 `30280`（约 161–184 kbps）、`30232`（约 65–133 kbps）、`30216`（约 67 kbps）；
- 589P p1 的 `30280` 达到 319,048 bps；
- 没有 FLAC 时选 `bandwidth` 最大的 AAC 即可（现有 `pick_audio()` 就是这个逻辑）。

### 1.5 到 1080P+ 最低需要什么 Cookie

| 目标 | 最低 Cookie | 说明 |
|---|---|---|
| 480P | 无 / 仅 `buvid3` | 当前匿名实际上限 |
| 720P | **`SESSDATA`** | 普通登录账号即可；`buvid3` 建议带，`b_nut` 只是时间戳，不是鉴权 |
| 1080P | **`SESSDATA`** | 普通登录账号即可；这是“免费账号能到的最高档” |
| 1080P+（112） | **大会员账号的 `SESSDATA`** | 普通 SESSDATA 请求 112 通常回落 80；本次无大会员 Cookie，未能实测确认 |
| 1080P60（116） | **大会员账号的 `SESSDATA`** | 同上 |
| 4K/HDR/杜比 | 大会员 `SESSDATA` + 对应 `fnval` 位 + `fourk=1` | 本次样本稿件本身没有这些档，给了会员也取不到 |

**结论：如果只补一条 Cookie，补 `SESSDATA`；要 1080P+，必须是大会员账号的 `SESSDATA`。** `buvid3`/`b_nut` 只能证明“有个匿名设备”，不能解锁 720P 以上。

---

## 2. 斗鱼：只有 480P 标清

样本：`data/douyu_shows.json` 中 2021-05-14 20 点场，hash `jwzOvpOVO3XWZVRm`。

命令：

```bash
cd /home/ubuntu/HanserLIVE_SUPERLIB
node tools/dy_play.js jwzOvpOVO3XWZVRm
```

`dy_play.js` 只打印前 2000 字符；为了看全量清晰度，本次在 `/tmp` 复制脚本并去掉 `.slice(0,2000)`（未改仓库文件）：

```bash
sed 's/\.slice(0,2000)//' tools/dy_play.js > /tmp/dy_full.js
node /tmp/dy_full.js jwzOvpOVO3XWZVRm
```

返回（节选，URL 已省略）：

```json
{
  "error": 0,
  "msg": "请求正常",
  "data": {
    "timestamp": 7200,
    "thumb_video": {
      "normal": {
        "name": "标清480P",
        "stream_type": "normal",
        "level": 10,
        "stream_format": "264",
        "bit_rate": 1353341,
        "fsize": "1313901920",
        "has_pms": 1
      }
    },
    "p2pmeta": {"p2p": 0},
    "cdn": "tx"
  }
}
```

解读：

- `thumb_video` 只有 `normal` 一档，**没有 `high`/高清档**；
- 名称“标清480P”，H.264，`bit_rate=1,353,341 bps ≈ 1.35 Mbps`；
- `timestamp=7200s`（2 小时），`fsize=1,313,901,920 B ≈ 1.31 GB`；
- 按码率算：1.353 Mbps × 7200s ÷ 8 = 1.218 GB；`fsize` 比理论值大约 8%，以 `fsize` 为准更接近实际下载体积；
- 折算约 **0.61–0.66 GB/小时**，2 小时场约 **1.2–1.3 GB**。

斗鱼这 129 场全部是 2021 年及以前的原始档，本次抽样没有看到 720P/1080P 档。若后续接口返回 `high`/`super`，按同样方式取 `bit_rate` 和 `fsize` 即可；当前按 480P 计入。

---

## 3. 优酷：匿名 -6004，必须登录

现状与仓库既有结论一致（见 [REPLAY_SEARCH_REPORT.md](REPLAY_SEARCH_REPORT.md)、[使用指南.md](../docs/使用指南.md)）：

- 视频页本身返回 200，标题、UP 主、时长等元数据完整；
- 匿名拉流（yt-dlp / 播放接口）统一返回 **`-6004`**：“该账号检测到有可疑违规、侵权等行为，已限制播放”；
- 这不是某一个 UP 主被封，而是**未登录播放拦截**；换出口 IP 结果相同；
- 需要登录优酷账号后才能取流。本机没有优酷登录态，因此本次无法测优酷清晰度，也无法把优酷纳入 858 的容量估算。

本次复现命令：

```bash
yt-dlp --simulate \
  'https://v.youku.com/v_show/id_XMjkyMDE1NDM5Ng==.html'
# ERROR: [youku] ... -6004: 该账号检测到有可疑违规、侵权等行为，已限制播放
```

结论：**优酷当前不可作为匿名批量源；需要登录 Cookie。** 本批 858 场（B 站 498 + 斗鱼 129 + 粉丝 231）不含优酷；优酷只是 2017 早期少量补档线索，清晰度未测、容量另计。由于只有个位数到十几条早期片段，对 6TB 总量影响很小。

---

## 4. 体积估算：6TB 能装下哪一档

### 4.1 先修正总量口径

仓库 [MP3 归档验收报告](../output/MP3_ARCHIVE_REPORT.md) 的 858 场实际构成是：

| 来源 | 场次 | 小时 | 平均时长 |
|---|---:|---:|---:|
| 官方 B 站 | 498 | 1561.0 h | 188.1 min |
| 斗鱼原始档 | 129 | 329.2 h | 153.1 min |
| 粉丝校验档（589P 为主） | 231 | 400.6 h | 104.1 min |
| **合计** | **858** | **2290.8 h** | **160.2 min** |

下面按 **2290.8 小时** 实算；按 2300 小时算只会高约 0.4%。

### 4.2 各档码率与全量体积

公式：

```text
体积(TB) = 总码率(Mbps) × 小时数 × 3600 × 10^6 ÷ 8 ÷ 10^12
1 Mbps 跑 2290.8 小时 ≈ 1.031 TB
```

| 档位 | 视频码率 | 音频 | 合计 | 2290.8h 总体积 | 备注 |
|---|---:|---:|---:|---:|---|
| 480P（官方中位） | 0.311 Mbps | 0.160 Mbps | 0.471 Mbps | **486 GB / 0.49 TB** | 实测 |
| 480P（589P 中位） | 0.772 Mbps | 0.160 Mbps | 0.932 Mbps | **961 GB / 0.96 TB** | 实测 |
| 720P | 1.5 Mbps | 0.160 Mbps | 1.66 Mbps | **1711 GB / 1.71 TB** | 估算；上限 2.0 Mbps → 2.23 TB |
| 1080P | 2.5 Mbps | 0.160 Mbps | 2.66 Mbps | **2742 GB / 2.74 TB** | 估算；上限 3.0 Mbps → 3.26 TB |
| 1080P+ | 5.0 Mbps | 0.160 Mbps | 5.16 Mbps | **5319 GB / 5.32 TB** | 估算；上限 6.0 Mbps → 6.35 TB |
| 1080P+（按上限） | 6.0 Mbps | 0.160 Mbps | 6.16 Mbps | **6350 GB / 6.35 TB** | 上限场景，超过 6TB |

> 重要限制：本机没有 `SESSDATA`，**720P/1080P/1080P+ 的真实带宽无法在本机实测**。表中的 720P/1080P/1080P+ 是用 B 站公开码率上限与 480P 实测比例做的估算；其中 1080P+ 的 6 Mbps 来自 B 站 2018 年清晰度公告（720P 上限 2 Mbps、1080P 上限 3 Mbps、1080P+ 上限 6 Mbps）。2024 年后新投稿的 1080P AVC 上限有提高（有 8–9 Mbps 的案例），所以 1080P+ 的真实值可能高于 5 Mbps，拿到会员 Cookie 后应复测。参考：[B 站取流文档](https://github.com/socialsisteryi/bilibili-api-collect/blob/master/docs/video/videostream_url.md)、[B 站 2018 清晰度公告](https://www.bilibili.com/blackboard/activity-quality2pc.html)、[2024 码率上限讨论](https://www.bilibili.com/opus/891188718777401379)。

单场平均（按 858 场、2.67 h/场）：

| 档位 | 约 GB/场 |
|---|---:|
| 480P 官方 | 0.57 GB |
| 480P 粉丝 | 1.12 GB |
| 720P | 1.99 GB |
| 1080P | 3.2 GB |
| 1080P+ | 6.2 GB |
| 1080P+ 上限 | 7.4 GB |

### 4.3 按真实构成的“最高可用档”估算

用本次抽样分布：

- 官方 498 场：43% 1080P+、47% 1080P、7% 720P、3% 1080P60（1080P60 按 6.16 Mbps 计）；
- 粉丝 231 场：60% 720P、25% 480P、15% 1080P；
- 斗鱼 129 场：1.353 Mbps（含音频）。

| 场景 | 估算总量 | 6TB 剩余 | 判断 |
|---|---:|---:|---|
| A. 按抽样分布，逐场取最高可用 | **3.14 TB** | 2.86 TB（48%） | 很宽裕 |
| B. 官方全部按 1080P+ 5.16 Mbps，粉丝/斗鱼按抽样 | **4.12 TB** | 1.88 TB（31%） | 可以 |
| C. 官方全部按 1080P+ 上限 6.16 Mbps，粉丝全部按 1080P 上限 3.16 Mbps，斗鱼 1.353 Mbps | **5.10 TB** | 0.90 TB（15%） | 勉强，低于建议余量 |
| D. 2290.8h 全部按 1080P+ 6.16 Mbps | **6.35 TB** | -0.35 TB | 装不下 |
| E. 2290.8h 全部按 1080P 2.66–3.16 Mbps | **2.74–3.26 TB** | 2.7–3.3 TB | 很宽裕 |

结论：

- **6TB 装得下“逐场最高可用档”**：按本仓库真实构成，最可能是 A（约 3.1TB），悲观到 C 也只有约 5.1TB。
- **6TB 装不下“所有 2290.8 小时都是 1080P+ 6Mbps”**：D 约 6.35TB，已经超过 6TB；如果未来官方稿件码率普遍顶到 6–9 Mbps，需要 8TB。
- **纯 1080P 档非常安全**：2.74–3.26TB，6TB 能剩一半左右。
- 6TB 是十进制标称；扣文件系统、MP4 封装、下载临时分片、重试残留，建议**实际用量不要超过 5.0–5.2TB**，即预留 **0.8–1.0TB（约 15–17%）**。A/B 场景都满足；C 场景刚好踩线；D 不满足。

### 4.4 推荐档位

| 目标 | 推荐 |
|---|---|
| 只要稳、不折腾 Cookie | 480P：0.5–1.0TB，最省 |
| 画质/容量平衡 | **720P：1.7–2.2TB，6TB 余量 3.8TB 以上** |
| 推荐默认档 | **1080P：2.7–3.3TB，6TB 余量约 2.7–3.3TB（45–55%）** |
| 追求最高可用 | **1080P+（有则取，无则 1080P/720P）：抽样估算 3.1TB；设 5.0TB 红线，超过后剩余回退 1080P** |
| 要“所有官方都 1080P+ 顶满” | 建议 8TB，6TB 只有 15% 余量，风险偏高 |

**推荐：以 1080P（qn=80）为保底，逐场尝试最高可用档（最高到 1080P+/1080P60），总预算按 5.0TB 控制。** 这样既满足“最高可用”，又给 6TB 留出约 1TB 安全余量；真的按抽样跑完约 3.1TB，余量会非常舒服。

---

## 5. 下载可行性：Referer + 有界 Range，以及 ffmpeg 合并

### 5.1 实测：视频流和音频流的行为

对 `BV1MU4y1w7yT` 的 480P 视频轨和最高码率 AAC 音频轨做 curl 测试（不保存文件，只看状态码/下载字节）：

| 测试 | 视频流 | 音频流 |
|---|---|---|
| 不带 Referer + `Range: bytes=0-1023` | **403** | 206（本条音频 CDN 未拦） |
| 带 Referer + `Range: bytes=0-1023` | **206，1024 B** | **206，1024 B** |
| 带 Referer + `Range: bytes=0-`（无界） | 206，5 秒下了 7.9MB / 总 533MB，未停 | **403** |
| 带 Referer + 不带 Range | **567**（非标准状态） | **403** |

结论：

- **视频流必须带 `Referer: https://www.bilibili.com/`**；不带直接 403。
- **必须用有界 Range**：`bytes=start-end` 返回 206；无界 `bytes=0-` 虽然视频端会开始回数据，但不会按预期截断，等于全量流；不带 Range 视频端返回 567。
- 音频端在有界 Range + Referer 下稳定 206；无界/不带 Range 会 403。个别 CDN 对音频的 Referer 校验可能比视频松，但**统一带 Referer 最稳**。
- 现有 `tools/mp3lib.py::download()` 已经实现了“Referer + 4MB 有界分片 + 镜像轮换 + Content-Range 校验”，**可以直接复用到视频流**，不需要另写下载器。

伪代码：

```python
import sys
from pathlib import Path
sys.path.insert(0, "tools")
import mp3lib

# video_url / audio_url 来自 playurl 的 dash.video[].baseUrl / dash.audio[].baseUrl
mp3lib.download(video_url, Path("work/xxx.video.m4s"),
                referer="https://www.bilibili.com/",
                alts=video.get("backupUrl") or [])
mp3lib.download(audio_url, Path("work/xxx.audio.m4s"),
                referer="https://www.bilibili.com/",
                alts=audio.get("backupUrl") or [])
```

注意：

- playurl 返回的 URL 有效期约 **120 分钟**，不要提前批量取好 URL 再慢慢下；**每场下载前现取**。
- 优先用 `baseUrl`，失败时轮换 `backupUrl`；`mp3lib.download()` 的 `alts` 就是做这个的。
- 分片大小 4MB 是现有实现的经验值；视频码率高时可适当加大到 8MB，但不要用无界 Range。

### 5.2 ffmpeg 合并（不重编码）

DASH 的视频和音频是两条流，下载后直接 `-c copy` 封装 MP4：

```bash
ffmpeg -y -hide_banner \
  -i work/xxx.video.m4s \
  -i work/xxx.audio.m4s \
  -map 0:v:0 -map 1:a:0 \
  -c copy \
  -movflags +faststart \
  output/xxx.mp4
```

说明：

- `-map 0:v:0 -map 1:a:0` 只取第一条视频和第一条音频，避免把封面/字幕/多音轨带进去；
- `-c copy` 不重编码，速度约等于磁盘/网络复制；
- `-movflags +faststart` 把 moov 放到文件头，网页/播放器可边下边播；
- 如果选 HEVC（codecid=12），建议加 `-tag:v hvc1`，Apple/QuickTime 兼容性更好；
- 如果选 AV1（codecid=13），ffmpeg 通常会自动写 `av01` tag，老播放器可能不支持，归档建议保留 AVC 或 HEVC；
- 如果 ffmpeg 不认识 `.m4s` 扩展名，把文件改名为 `.mp4`，或在 `-i` 前加 `-f mp4`；
- 不建议加 `-shortest`（音视频长度略有差异时可能截掉结尾），除非你确认音轨更长。

### 5.3 选流建议

1. 先看 `dash.video`，按 `id` 取最高 qn（不是看 `quality`，也不是看 `accept_quality`）；
2. 同一 qn 下可能有多条 codecid：
   - 要兼容性：选 `codecid=7`（AVC）；
   - 要省空间：选 `codecid=13`（AV1）或 `12`（HEVC），但先确认播放端支持；
   - 不要盲选“码率最低”，低码率不等于同画质，尤其老 589P 的 HEVC 可能反而更差。
3. 音频选 `dash.audio` 中 `bandwidth` 最大的一条；有 `dash.flac.audio` 时优先 FLAC（本次样本没有）。
4. 下载完用 `ffprobe` 校验时长/分辨率/编码，再删 `.m4s` 临时文件。

---

## 6. 机器上的登录 Cookie 痕迹

搜索范围：`~/.config`、`~/.local/share`、`~/.cache`、`~/.mozilla`、`/tmp`、`tools/`、常见 shell history 与 cookie 存储。**只记录文件名和 cookie 名，不记录任何值。**

| 路径 | 发现的 cookie 名 | 是否有 SESSDATA |
|---|---|---|
| `tools/.bili_cookies.json` | `buvid3`, `b_nut` | **否** |
| `/tmp/amd_cookies.txt` | `buvid3`, `b_nut` | **否** |
| `/tmp/bili_ck.json` … `/tmp/bili_ckB.json`（多份） | `buvid3`, `b_nut` | **否** |
| `/tmp/bili_netscape.txt` | `buvid3`, `b_nut`, `X-BILI-SEC-TOKEN` | **否** |
| `/tmp/bili-cookies.txt` | `buvid3`, `buvid4`, `X-BILI-SEC-TOKEN` | **否** |
| `/tmp/bili_socks_cookies.txt`、`/tmp/bili.jar` | `buvid3`, `b_nut` | **否** |
| `/tmp/fcb.cookies` | 匿名结构，仅 buvid 类 | **否** |
| `~/.config/orca/Cookies`、`~/.config/orca/Partitions/orca-browser/Cookies` | 浏览器 cookie 存储，字符串扫描无 SESSDATA | **否** |
| `~/.local/share/epiphany/cookies.sqlite` | 同上 | **否** |
| `~/.config/ydc/cookies.json`、`~/.config/youdaocloud/cookies.json` | 有道云盘 cookie，与 B 站无关 | **否** |
| `/tmp/kr-search.json`、`/tmp/s.json` | 只是搜索结果 HTML 里出现“SESSDATA”这个词，不是 cookie 值 | **否** |

结论：**本机没有可用的 B 站登录态，也没有 SESSDATA。** 现有 B 站 cookie 全是匿名 `buvid3/b_nut`，这解释了为什么所有 playurl 都停在 480P。要拿 720P/1080P/1080P+，必须从别处注入一条有效的 `SESSDATA`；要 1080P+ 还需要大会员账号。

> 安全提醒：不要把这些 cookie 文件提交到仓库；`tools/.bili_cookies.json` 已在 `.gitignore` 中，但 `/tmp` 下的副本不在版本控制里，仍可能被其他进程读取。

---

## 7. 建议（最后一段）

**先补 Cookie，再谈最高清晰度。** 当前机器只有匿名 `buvid3/b_nut`，B 站实际能拿到的视频上限是 480P；`quality=64` 只是标签，DASH 视频轨只有 480P/360P。补一条普通账号的 `SESSDATA` 可到 1080P；要 1080P+（qn=112）或 1080P60（qn=116），必须是大会员账号的 `SESSDATA`。优酷同样需要登录，斗鱼这批只有 480P/1.35Mbps。

**容量上，6TB 够用，但要按“逐场最高可用”而不是“全部 1080P+ 顶满”来理解。** 真实构成是官方 498 场（1561h，抽样 90% 为 1080P/1080P+）+ 斗鱼 129 场（329h，480P）+ 粉丝 231 场（400.6h，多为 720P），逐场最高可用估算约 **3.1TB**；即使官方全部按 1080P+ 6Mbps 上限、粉丝全部按 1080P 上限，也只有约 **5.1TB**，6TB 仍能装下，但只剩约 15% 余量。真正装不下的是“2290.8 小时全部 1080P+ 6Mbps”（约 **6.35TB**）。因此建议：**默认目标 1080P，逐场尝试最高可用档，总用量红线设 5.0TB；超过红线后剩余场次回退 1080P。** 如果一定要所有官方都 1080P+ 顶满，直接上 8TB 更稳妥；若拿到会员 Cookie 后实测 1080P+ 普遍超过 6Mbps（2024+ 新稿有 8–9Mbps 的案例），6TB 的余量会进一步收窄，也应按 8TB 规划。

**下载实现可以直接复用现有音频管线。** 视频流**必须**带 `Referer: https://www.bilibili.com/`，并且用有界 `Range`；音频流也建议统一带（个别 CDN 音频不校验 Referer，但统一带最稳）。`mp3lib.download()` 的 4MB 分片逻辑可直接用；URL 约 120 分钟过期，必须每场现取。下载后 `ffmpeg -c copy` 封装 MP4，保留 AVC 兼容性或选 AV1/HEVC 省空间。拿到 SESSDATA 后，建议先抽 3–5 条 1080P+ 稿件复测真实 `bandwidth`，把本文 1080P/1080P+ 的估算替换成实测值，再启动全量 858 场。
