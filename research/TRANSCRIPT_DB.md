# 全量时间戳转录资料库（人工 + 有道 ASR 合并）

产出时间：2026-12-18。**879 场全覆盖**，人工优先补专有名词/多语言，ASR 补游戏段与缺口，并给出可检索的时间戳。

## 交付物

| 文件 | 说明 |
|---|---|
| `data/transcript_db.sqlite` | SQLite 资料库（本地生成，不入 git；266MB） |
| `data/transcript_db/<date>.jsonl.gz` | 每场一行 JSON 的合并时间轴（26MB gz，已入 git） |
| `data/transcript_db_stats.json` | 统计 |
| `tools/build_transcript_db.py` | 构建脚本（可重跑） |
| `tools/transcript_search.py` | 命令行检索 |

## 合并规则

1. **人工转录**：`archive.json.content`，兼容 `0：10`、`0.10：`、`0.00；` 等写法，统一按 `H:MM` 解析；剔除期号/标题/记录负责/校对/HTML 注释壳。
2. **时间戳精修**：把人工每个 cue 的文本与 ASR 按分钟切分的 3-gram 比对，在原始时间 ±10 分钟内找最佳匹配分钟；命中显著（≥0.02）则用精修时间，否则保留原时间。**20,278 个 cue：7,269 个未偏移，15,232 个在 ±2 分钟内，中位偏移 1 分钟。**
3. **人工优先、ASR 兜底**：人工 cue 有实义内容时覆盖其时间区间（人工文本准确，含歌名/人名/日英文）；**该区间外的 ASR 句全部保留**；仅注释/占位（如“游戏环节不参与本次记录”“开播”“下播”）不算覆盖，游戏段由 ASR 补。
4. 人工没有的日期（283 场）整场使用 ASR；人工 596 场。

## 合并后的规模

| 项 | 数值 |
|---|---|
| 文档（日期） | **879**（596 有人工，283 仅 ASR） |
| 人工 cue | 20,278（2.79M 字） |
| ASR cue 总数 | 1,124,215 |
| 合并时间轴段 | **533,396** = 人工 20,278 + ASR 513,118 |
| 合并后文本量 | 27.4M 字（原 ASR 65M 字中，人工覆盖区改用人工文本） |
| 数据库 | 271MB；JSONL.gz 26MB |

## SQLite 结构

```sql
docs(date PK, title, source, duration_min, has_human, style, human_cues, asr_cues, human_last_min, asr_last_min)
human(date, idx, start_orig, start_refined, end_refined, text, is_content)
asr(date, start, end, text)                -- 全部 ASR 原句，逐字检索
segments(date, seq, start, end, kind, text) -- 合并时间轴（human/ asr），播放器/检索直接用
```

## 用法

```bash
# 关键词检索（合并时间轴）
python3 tools/transcript_search.py "户松遥" --limit 5
python3 tools/transcript_search.py "护松要" --date 2020-09-02      # ASR 误转写法也能搜到
python3 tools/transcript_search.py "游戏环节不参与" --kind human
# SQL 直接查
sqlite3 data/transcript_db.sqlite "select date,start,kind,text from segments where text like '%快乐崇拜%' limit 10"
```

例：`户松遥` 命中人工（准确写法），`护松要` 命中 ASR（同音误写）——两套内容都在库里，靠时间戳对上。

## 注意

- 人工是**摘要/记录稿**（非逐字），部分场次只到片尾的 ~80%，游戏段常不记；合并后这些区间由 ASR 覆盖。
- 人工时间戳是分钟级粗粒度；精修基于 3-gram 相似度，属于启发式（±1 分钟为主，最多 ±10 分钟），`start_orig` 和 `start_refined` 都保留。
- ASR 对日/英文、人名、歌名有误转（如“户松遥→护松要”）；这类词建议按人工文本校对或维护纠错表。
