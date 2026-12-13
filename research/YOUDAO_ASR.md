# 有道云盘（hardware-cloud-disk）语音转写 / 字幕能力调研

- 调研日期：**2026-12-13 UTC**
- 调研对象：`https://hardware-cloud-disk.youdao.com`（硬件云盘 / 有道云听 `yunting.youdao.com`）
- 方式：只读静态分析（仓库 `docs/`、`sdk/`、`artifacts/`）+ 账号内**只读**接口探测（无上传、无删除、无状态变更）
- 结论标签：`[实测]` = 本次在真实账号上跑通；`[静态]` = 仅从官方前端 / APK 反编译读到

---

## 0. TL;DR

1. **存在“对已有音频触发转写”的接口，而且它就是云盘官方的「制作字幕」功能**：
   `POST /cloud/file/subtitle/make`（表单：`articleKey, columnKey, langType, translate, isCheckSign[, userid]`），
   异步执行，返回 `taskId`；结果以 **LRC 字幕**（以及可编辑的逐句 `subtitleList`）写回该 article，`lrcStatus` 由 `0 → 1`。
   `[静态]` + `[实测]`（接口存在性、任务列表、已有产物均已验证；**未**触发新任务）
2. **不会自动触发**。上传 mp3/mp4 后 `lrcStatus` 恒为 0；必须在「听力工具 → 制作字幕」手动发起，
   或直接调上面的接口。证据：目标专辑 40 条音频 **全部 `lrcStatus=0`**；全账号只有 1 条历史任务。`[实测]`
3. **状态轮询**：`POST /cloud/file/subtitle/status`（`taskId`）返回 `{status: INITIAL|SUCCESS|FAIL}`；
   但实测对已完成任务/未知 id 一律返回 `INITIAL`，**不可靠**。可靠信号是列表/详情里的 `lrcStatus`
   或 `GET /cloud/subtitle/taskList`（返回 `status/lrcStatus`）。`[实测]`
4. **计费/配额：客户端里完全没有字段**，官方 FAQ 也不提收费。只有客户端硬限制（单批 ≤10、队列 ≤1000、文件 ≤200MB）
   和语言限制（**仅 `zh-CHS` / `en`**）。真实后端是否有每日次数/时长上限，**无法从静态+只读探测确认**。`[静态]`
5. **没有** `/cloud/ai/*`、`/cloud/asr/*` 这类“AI 转写”接口族；云盘侧统一叫 **subtitle / lrc**。
   有道云笔记侧另有 `POST /yws/mapi/third/audio2txt/asr`（纯文本、无时间戳、**有 remainCount 配额**），是另一套东西。`[静态]`
6. 对 124.7 小时的中文直播回放做云端 ASR，**不建议**：语言只有中/英、无热词、失败不退款未知、批量不可控。
   更稳的是**本地 FunASR/Whisper + 强制对齐出 LRC**，再用官方 `batchUploadLRC` / `subtitle/save` 回填。

---

## 1. 关键词搜索结果（仓库内）

搜索词：`转写 / 转录 / ASR / asr / transcript / lrc / lyric / 字幕 / audioLang / lrcStatus / 语音识别 / 识别`。

| 位置 | 命中 | 说明 |
|---|---|---|
| `docs/protocol/02-hardware-cloud-disk.md:145` | 「字幕生成 `POST /cloud/file/subtitle/make`、`/cloud/file/subtitle/status`，参数 `userid,articleKey,columnKey,langType,translate,isCheckSign`」 | 仓库里唯一直接描述该能力的地方 |
| `docs/protocol/02-hardware-cloud-disk.md:95-97` | Article 字段：`audioLang, syncContent, encryptLrcContent, lrcStatus, isCreatingLrc` | 数据模型 |
| `docs/03-static-analysis.md:120-121` | `createLrc` / `getLrcTaskStatus` Retrofit 方法 | APK 侧权威 |
| `docs/03-static-analysis.md:158-164` | `makeIrc / getIrcDetail / saveIrcDetail / translateIrcDetail / hearingTaskList / deleteTask` | 云听侧完整字幕接口族 |
| `docs/device/00-architecture.md:290-291` | 「`/cloud/file/batchUploadLRC` 给已有音频补字幕」「`/cloud/file/subtitle/make` 异步生成字幕」 | |
| `docs/06-openlist.md` | **无**任何 ASR/字幕内容 | 该文只讲 OpenList 驱动契约 |
| `sdk/youdaocloud/*.py` | **0 命中**（`转写/asr/transcript/lrc/subtitle` 均无） | SDK **尚未实现**字幕能力 |
| `tools/*.py`、`tools/*.sh` | **0 命中** | 同样未实现 |

> 也就是说：SDK 目前只能 list/upload/delete/move，**字幕相关一行都没有**，自动化需要新写。

---

## 2. 前端产物（`artifacts/`）里的调用点

### 2.1 云听 Web：`artifacts/web-yunting/app.04283ff2.js.map` → 原始源码

source map 直接还原出了官方源码（比压缩 bundle 好读）：

`webpack:///./src/services/urlConfig.js`：

```js
// 系统异步制作字幕并上传到单曲
export const makeIrc = {
  type: 'post',
  url: '/cloud/file/subtitle/make',
};
export const getIrcDetail   = { type: 'get',  url: '/cloud/subtitle/detail' };
export const saveIrcDetail  = { type: 'post', url: '/cloud/subtitle/save' };
export const translateIrcDetail = { type: 'get', url: '/cloud/subtitle/translate' };
export const deleteTranslate    = { type: 'get', url: '/cloud/subtitle/deleteTranslate' };
export const hearingTaskList    = { type: 'get',  url: '/cloud/subtitle/taskList' };
export const deleteTask         = { type: 'post', url: '/cloud/subtitle/deleteTask' };
export const deleteLrc          = { type: 'get',  url: '/cloud/article/deleteLrc' };
```

同文件第 1 行注释还留着内部 Confluence 链接，标题即
「**4. 系统异步制作字幕并上传到单曲**」——这是官方对该接口的定性。

`webpack:///./src/services/index.js`：所有请求都是 **FormData + `product=apollo` + `withCredentials:true`**：

```js
const bondParams = { product: 'apollo' };
post(baseUrl, data = {}, option) {
  const params = { ...bondParams, ...data };
  const fd = new FormData();
  Object.keys(params).forEach(k => fd.append(k, params[k]));
  ... method:'post', withCredentials:true, data: fd
}
```

`webpack:///./src/components/NavSider/components/useIntro/UseConfig.js`（官方 FAQ，可直接引用）：

> **如何生成字幕？**「点击【听力工具】- 点击【制作字幕】- 选择音频语言 - 点击【选择】选择音频文件 - 点击【确认】」
> 「以上操作完成后就可以在【任务列表】中查看字幕生成的进度了」
> 「选择正确的音频文件语言可以提高生成字幕的准确性」
> 「杂音少、无杂音的音频字幕识别准确率可达 **95.78%** 以上」
> 「点击任务列表中的【删除任务】已生成的字幕文件和音频文件不会被删除」

→ 这已经明确：**（a）是语音识别（讲准确率），（b）手动发起，（c）异步任务 + 任务列表。**

### 2.2 云听 Web：`artifacts/yunting/hearing.462b20ca.js`（“听力工具”页）

真正的请求参数（第 25566 字节附近）：

```js
a.push(Object($["a"])({
  langType: e.langType,   // 'en' | 'zh-CHS'
  translate: 0,
  columnKey: t,
  articleKey: n,
}))
```
`$["a"]` = `makeIrc`，`$["b"]` = `deleteTask({taskKey})`，`$["c"]` = `hearingTaskList({type: 'all'})`。
UI 文案与状态映射（同一文件）：

```js
0 === t ? " 进行中 " : 1 === t ? " 已完成 " : "字幕生成失败"
```
即 **任务状态 `0=进行中, 1=已完成, 2=失败`**。
另有 toast：`"目前仅支持mp3、mp4格式文件批量制作"`（→ mp4 也支持）。
任务列表页每 **1 秒** 刷新一次（`setInterval(() => h(), 1e3)`），注意这是 **list 轮询**，不是 status 轮询。

### 2.3 云听 Web：`artifacts/yunting/hearingDetail.5b0fee6c.js`（字幕编辑页）

```js
Object(q["b"])({ articleKey: d, columnKey: f }).then(t => {
  c.value = (t.data?.subtitleList) || [];   // 逐句字幕
  ...
  if (subtitle.data?.trans) s.value = true; // 是否已有译文
});
```
`q["b"]` = `getIrcDetail`。→ **`GET /cloud/subtitle/detail` 返回 `{article, subtitleList}`**。

### 2.4 APK（智慧学习 1.8.11）反编译

`artifacts/smali/wisdom/com/youdao/cloud/drive/net/api/CloudDriveApi.smali:384-430`：

```smali
.method public abstract createLrc(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;
                                  Ljava/lang/String;IZ)Lio/reactivex/Single;
    @Field("userid")      p1
    @Field("articleKey")  p2
    @Field("columnKey")   p3
    @Field("langType")    p4
    @Field("translate")   p5   # int
    @Field("isCheckSign") p6   # boolean
    @POST("/cloud/file/subtitle/make")
```

`...:1082-1119`：

```smali
.method public abstract getLrcTaskStatus(Ljava/lang/String;Ljava/lang/String;Z)
    @Field("userid")      p1
    @Field("taskId")      p2
    @Field("isCheckSign") p3
    @POST("/cloud/file/subtitle/status")
```

实体类（`.../net/entity/cloud/`）：
- `CreateLrcResultData` → 字段只有 **`taskId`**
- `CreateLrcStatusData` → 字段只有 **`status`**（字符串）
- `LrcLanType`（`LrcLanType.smali:86-107`）→ 枚举只有两个：
  `ZH("ZH","zh-CHS","中文")`、`EN("EN","en","英文")`

`artifacts/smali/wisdom/.../page/manager/CreateLrcManager.smali`（真正的任务管理器）：

| 行 | 内容 |
|---|---|
| `714` / `728` | `if (taskList.size() > 10)` → toast `cloud_drive_max_single_group_task_count`（**单批最多 10 个**） |
| `745` / `759` | `if (taskSize() > 1000)` → toast `cloud_drive_max_group_task_count`（**队列最多 1000**） |
| `startNextTask$2.smali:487` | `const-wide/16 v10, 0x1388` → `delay(5000)`（**APK 每 5 秒轮询一次 status**） |
| `startNextTask$2$2$1.smali:393/405` | `status == "SUCCESS"` / `status == "FAIL"`，其余继续轮询 |
| `createLrcFile$2$1` | 成功后把返回的 `taskId` 塞进 `LrcTask`，开始轮询 |

---

## 3. 实测记录（只读，2026-12-13）

环境：`/home/ubuntu/YoudaoCloud/.venv/bin/python` + `sdk/youdaocloud`，cookie 来自
`~/.config/ydaocloud/cookies.json`（`DICT_SESS` + `DICT_LOGIN`），**未签名**（Web 模式）即可。
`userid` = 当前绑定设备的 YID（37 字符，`resolve_userid()` 正常返回）。

### 3.1 目标专辑字段（columnKey `C_CBED533B29214C5C87FCBA595670BA1D`）

`POST /cloud/column/articleListByPage`（`pageSize=50`，返回 `hasMore`）分页取全：

```
total articles: 40
lrcStatus dist: {0: 40}          ← 全部没有字幕
audioLang dist: {en: 40}         ← 全部是 en（上传默认值，内容是中文！）
isVideo       : {1: 40}
articleType   : {SYNC: 40}
total duration: 449,061 s = 124.7 h
total size    : 5.4 GB
```

**单条原始返回**（节选，`audioUrl` 截断）：

```json
{
  "createTime": 1797142529000, "product": "apollo",
  "columnKey": "C_CBED533B29214C5C87FCBA595670BA1D",
  "articleKey": "A_A89002239587423E84D95861F61A7F6F",
  "articleType": "SYNC", "userId": "urs-phone…@163.com",
  "title": "2026-10-26.mp3", "syncContent": "", "encryptLrcContent": "",
  "audioUrl": "https://hardware-yd.nosdn.127.net/9e70c861…mp3",
  "audioDuration": 10061, "audioSize": 120733750,
  "audioLang": "en", "status": 1, "publishTime": 1797142530000,
  "version": "1", "lrcStatus": 0, "isVideo": 1
}
```

**结论**：
- 字段集合 = `articleKey, columnKey, title, audioUrl, audioSize, audioDuration, audioLang,
  articleType, userId, product, status, createTime, publishTime, version, syncContent,
  encryptLrcContent, lrcStatus, isVideo`。
- **没有** `transcript` / `asr` / `asrState` / `subtitleUrl` 之类字段；
  转写产物**不在 article 上**，而是在 **subtitle 资源**里（见 §3.3）。
- 文档里提到的 `isCreatingLrc` 在本账号的实际响应中**不存在**（可能是旧版字段）。

### 3.2 任务列表 `GET /cloud/subtitle/taskList?type=all`

```json
[{"createTime":1797138766000,
  "columnKey":"C_1FDEF4203919491B8A221BF863ABAEFE",
  "articleKey":"A_AEBABC1B82864CFDA1E0FFC591980146",
  "taskKey":"d9fcab83…d87c","title":"2026-11-30_偷袭！.mp3",
  "userId":"urs-phone…@163.com","langType":"en","translate":0,
  "duration":3303,"msg":null,"status":1,"lrcStatus":1,"articleStatus":1}]
```

→ 该账号**历史上只做过 1 次转写**（55 分 03 秒），`langType=en`。
`status=1`（完成）、`lrcStatus=1`、`msg` 为失败原因位。列表项同时带 `taskKey` 与 `articleKey/columnKey`。

### 3.3 转写产物：`GET /cloud/subtitle/detail?articleKey=…&columnKey=…`

```json
{"article": {… "lrcStatus":1 …},
 "subtitleList":[
   {"data":{"text":"What's its hamad? "},"endTs":89250,"startTs":86450,"id":2,"type":"TEXT"},
   {"data":{"text":"Work out. The metal has rude Shanghai. "},"endTs":125700,"startTs":93660,"id":6,"type":"TEXT"},
   {"data":{"text":"Turn the decoy on. "},"endTs":166650,"startTs":163250,"id":3,"type":"TEXT"},
   …
 ]}
```

- 时间戳是**毫秒**（`startTs/endTs`），`type:"TEXT"`，`data.text` 是句子；
  已译的句子会多一个 `data.trans`（`hearingDetail` 里判断 `data.trans`）。
- **这段文本是中文语音被 `en` 模型识别出来的结果**（"What's its hamad?" 显然是听错的），
  直接证明了：**识别语言由请求里的 `langType` 决定，不看 `audioLang`**；
  也证明了**用错语言会得到一堆看似英文的垃圾**，必须显式传 `zh-CHS`。

### 3.4 字幕在文件夹列表里的形态：`GET /cloud/column/getArticleAndTextFileList`

同一条音频会展开成 **两条**：`type:"article"`（mp3）与 `type:"lyric"`（.lrc），
两条都带 `taskKey`、`lrcStatus:1`：

```json
{"title":"2026-11-30_偷袭！.mp3","type":"article","lrcStatus":1,"taskKey":"d9fcab83…",
 "audioInfo":"{\"duration\":3303,\"lang\":\"en\",\"url\":\"…\"}"}
{"title":"2026-11-30_偷袭！.lrc","type":"lyric","lrcStatus":1,"taskKey":"d9fcab83…","audioSize":0}
```

### 3.5 歌词原文：`GET /apollo/lrc/articleKey`

```json
{"encryptLrc":"6Zb03h/4z2Iw5Q1N9qzZKJRsx2XJF6xSXZJj/qlMrNl/…"}
```

→ **LRC 内容是加密的**（`encryptLrc`，base64 密文，密钥不在前端）。
所以自动化若需要纯文本，**走 `subtitle/detail` 的 `subtitleList`，不要走 `getLyric`**。

### 3.6 `POST /cloud/file/subtitle/status` 的行为（重要）

| 传入 `taskId` | 返回 |
|---|---|
| 真实 taskKey `d9fcab83…d87c`（已完成任务） | `{"status":"INITIAL"}` |
| `00000000000000000000000000000000`（不存在） | `{"status":"INITIAL"}` |
| 空字符串 | `{"status":"INITIAL"}` |

→ 该接口对“未知/已结束”的 id 一律返回 `INITIAL`，**不能用来判断完成**。
而且 `make` 返回的是 `taskId`、`taskList` 里叫 `taskKey`，两者是否同一个 id 尚未证实。
**建议轮询 `articleListByPage` 的 `lrcStatus`（0→1/2）或 `subtitle/taskList` 的 `status`。**

### 3.7 未做的事（合规边界）

- **没有** 调 `subtitle/make`（会真的建任务、可能计费/写库），因此下列细节仍是**静态推断**：
  真实返回体、`taskId`/`taskKey` 是否一致、重复发起是否报错、是否有次数限制。
- 没有上传、没有删除、没有 `subtitle/save`、没有 `subtitle/translate`、没有 `article/updateStatus`。
- 只写了 `POST /cloud/file/subtitle/status`（纯查询）和三个 GET。

---

## 4. 接口规格汇总

| 用途 | 方法 | 路径 | 参数 | 返回 | 证据 |
|---|---|---|---|---|---|
| **发起转写（制作字幕）** | POST | `/cloud/file/subtitle/make` | `articleKey`（必）, `columnKey`（必）, `langType`=`zh-CHS`\|`en`（必）, `translate`=0/1（必，0=不翻译）, `isCheckSign`=false, `userid`（APK 带；Web 不带也可）, `product=apollo` | `{code:0, data:{taskId}}` | `CloudDriveApi.smali:384-430`；`urlConfig.js` makeIrc；`hearing.462b20ca.js` |
| 查任务状态 | POST | `/cloud/file/subtitle/status` | `taskId`, `isCheckSign`, `userid` | `{status:"INITIAL"\|"SUCCESS"\|"FAIL"}` | `CloudDriveApi.smali:1082-1119`；`startNextTask$2$2$1.smali:393/405` |
| 任务列表 | GET | `/cloud/subtitle/taskList` | `type=all`（另有进行中过滤）, `product` | **数组**：`taskKey, articleKey, columnKey, title, langType, translate, duration, msg, status, lrcStatus, articleStatus, createTime` | `hearing.462b20ca.js`；`[实测]` |
| 字幕详情 | GET | `/cloud/subtitle/detail` | `articleKey`, `columnKey` | `{article, subtitleList:[{data:{text,trans?},startTs,endTs,id,type}]}` | `hearingDetail.5b0fee6c.js`；`[实测]` |
| 保存/编辑字幕 | POST | `/cloud/subtitle/save` | 见 `hearingDetail`（整段 `subtitleList` 回写） | `{code:0}` | `urlConfig.js` `[静态]` |
| 翻译字幕 | GET | `/cloud/subtitle/translate` | `articleKey,columnKey,langType?` | — | `urlConfig.js` `[静态]` |
| 删译文 | GET | `/cloud/subtitle/deleteTranslate` | — | — | 同上 |
| 删任务记录 | POST | `/cloud/subtitle/deleteTask` | `taskKey` | `{code:0}` | `hearing.462b20ca.js` |
| 删字幕 | GET | `/cloud/article/deleteLrc` | `articleKey,columnKey` | — | `urlConfig.js` |
| 歌词（密文） | POST | `/apollo/lrc/articleKey` | `userid,articleKey,addLrc=false,product` | `{encryptLrc:"…"}` | APK `getLyric`；`[实测]` |
| 补字幕（上传 lrc） | POST | `/cloud/file/batchUploadLRC` | multipart `nosFiles`(lrc) + `articleKeys` + `columnKey` + `product` | `{code,data:{list:[{title,status,msg}]}}` | `docs/03-static-analysis.md:458` |

**方法/编码细节**：`make` 与 `status` 是 `application/x-www-form-urlencoded`（APK）或 `multipart/form-data`（Web，因为共用 `service.post` 的 FormData 封装）；服务端两者都吃。
**鉴权**：`DICT_*` cookie；实测 **不签名也能用**（`product=apollo` + cookie），APK 会额外签名 `isCheckSign=false`。

---

## 5. 调用示例

### 5.1 Python（用现有 SDK 的底层 `request`，**该方法本身会写库，请自行决定是否执行**）

```python
import sys; sys.path.insert(0, "/home/ubuntu/YoudaoCloud/sdk")
from youdaocloud.auth import load_cookies
from youdaocloud.cloud import HardwareCloud

hc = HardwareCloud(load_cookies())            # 读 ~/.config/ydaocloud/cookies.json
uid = hc.resolve_userid()

COLUMN = "C_CBED533B29214C5C87FCBA595670BA1D"
ARTICLE = "A_A89002239587423E84D95861F61A7F6F"

# 1) 发起转写（中文材料必须显式 zh-CHS，否则默认按 en 识别 → 垃圾文本）
r = hc.request("POST", "/cloud/file/subtitle/make", form={
    "product": "apollo",
    "userid": uid,
    "articleKey": ARTICLE,
    "columnKey": COLUMN,
    "langType": "zh-CHS",
    "translate": 0,
    "isCheckSign": "false",
})
print(r)          # 期望 {"taskId": "..."}

# 2) 轮询：优先看 lrcStatus（0 无 / 1 有 / 2 失败？）
import time
for _ in range(180):
    arts = hc.list_page(COLUMN, 1, 50)["articleList"]
    a = next(x for x in arts if x["articleKey"] == ARTICLE)
    if a["lrcStatus"] == 1:
        break
    time.sleep(30)

# 3) 取纯文本（毫秒时间戳，直接可拼 LRC）
d = hc.request("GET", "/cloud/subtitle/detail",
               params={"product": "apollo", "articleKey": ARTICLE, "columnKey": COLUMN})
for s in d["subtitleList"]:
    print(s["startTs"], s["endTs"], s["data"]["text"])
```

### 5.2 curl（只读的两个，安全）

```bash
COOKIE='DICT_SESS=…; DICT_LOGIN=…'
BASE='https://hardware-cloud-disk.youdao.com'

curl -s "$BASE/cloud/subtitle/taskList?product=apollo&type=all" -H "Cookie: $COOKIE"

curl -s "$BASE/cloud/subtitle/detail?product=apollo&articleKey=A_…&columnKey=C_…" \
     -H "Cookie: $COOKIE"
```

### 5.3 curl（会创建任务，**未执行**）

```bash
curl -s -X POST "$BASE/cloud/file/subtitle/make" -H "Cookie: $COOKIE" \
  --data-urlencode 'product=apollo' \
  --data-urlencode 'userid=<YID>' \
  --data-urlencode 'articleKey=A_…' \
  --data-urlencode 'columnKey=C_…' \
  --data-urlencode 'langType=zh-CHS' \
  --data-urlencode 'translate=0' \
  --data-urlencode 'isCheckSign=false'
```

---

## 6. 自动 vs 手动；状态与轮询

| 问题 | 结论 | 依据 |
|---|---|---|
| 上传 mp3/mp4 会自动转写吗 | **不会**。40 条音频 `lrcStatus` 全 0，账号仅 1 条历史任务 | `[实测]` §3.1/§3.2 |
| 需要手动吗 | 需要：UI 路径「听力工具 → 制作字幕 → 选语言 → 选文件 → 确认」 | 官方 FAQ（`UseConfig.js`） |
| 是异步任务吗 | 是，返回 `taskId`，另有任务列表、可删任务记录 | `CreateLrcResultData`, `subtitle/taskList` |
| 单批数量 | ≤ **10** 个/批 | `CreateLrcManager.smali:714` |
| 队列上限 | ≤ **1000** 条 | `CreateLrcManager.smali:745` |
| 轮询间隔（官方 APK） | **5 s**（`delay(0x1388)`） | `startNextTask$2.smali:487` |
| 终态字符串 | `SUCCESS` / `FAIL`（其余继续轮询） | `startNextTask$2$2$1.smali:393,405` |
| 列表页刷新 | 1 s 一次 `taskList` | `hearing.462b20ca.js` |
| 可靠的完成判据 | `article.lrcStatus == 1`（并出现 `type:"lyric"` 的 .lrc 条目）；失败看 `taskList[].status==2` + `msg` | `[实测]` §3.3/§3.4 |

---

## 7. 计费 / 配额 / 限制

### 7.1 客户端能看到的

| 项 | 值 | 证据 |
|---|---|---|
| 存储配额 | `allCapacity = 1099511627776`（1 TiB），`usedCapacity ≈ 8.27 GB` | `GET /cloud/user/getUserinfo` `[实测]` |
| 文件大小 | 单文件 ≤200 MB（mp4 ≤500 MB；实测有 120 MB / 183 MB 的 mp3 在库里） | `docs/03-static-analysis.md:181`, `[实测]` |
| 单批/队列 | 10 / 1000 | 见 §6 |
| 语言 | **仅 `zh-CHS` 与 `en`**（`LrcLanType` 只有两个枚举；没有日/韩/粤语） | `LrcLanType.smali:86-107` |
| 翻译 | `translate` 0/1，译文语言由 `langType` 的另一项决定（中↔英） | `hearing` 里 `en.other="zh-CHS"` |
| 计费字段 | **没有**。`getUserinfo` 只有容量；前端无 VIP/次数/额度字样；`subtitle/**` 无 remain 类接口 | 全量 grep `vip/会员/免费/次数/额度` 在 4 个 bundle 中 **0 命中** |

### 7.2 外部资料

- 官方/媒体口径只提「云听上传免费空间（200GB / 10TB，随产品代数不同）、自动生成字幕」，
  **没有任何“转写按时长收费/每日次数”的公开说明**（[快科技评测](https://news.mydrivers.com/1/810/810504_2.htm)、
  [苏宁商品页 FAQ](https://m.suning.com/product/0030003895/000000012405461585.html)）。
- 云笔记侧（不是云盘）的 ASR **明确有配额**：`GET /yws/mapi/third/audio2txt/status → data.remainCount`，
  还有 `GET /yws/mapi/vip-limit/status?key=audioInNote`；产品文案是「每月 180 分钟免费」。
  这反过来说明：**云盘侧没有 remainCount 接口，要么不限量，要么限流在后端且不可见**。

### 7.3 结论（诚实版）

- **没有证据表明单次转写收费**；账号里 55 分钟的任务正常完成，未被拦。
- **但“是否有隐藏的每日/总时长上限”无法确认**（需要真的批量跑才会撞到 403/429 之类）。
- 124.7 小时 = 7482 分钟。如果按云笔记那套“每月 180 分钟免费”逻辑，**必然撞墙**；
  但两套后端/配额体系不同，不能直接类比。
- **建议先做 1 条 10 分钟以内的小样本试跑**（人工点一次即可），观察是否出现任何配额提示，再决定是否批量。

---

## 8. 是否存在别的“AI/ASR”接口族？

| 候选 | 结果 |
|---|---|
| `/cloud/ai/*` | **不存在**（`artifacts/strings/*.txt` 29 条云盘路径、APK `CloudDriveApi` 全量方法、云听 bundle 均无） |
| `/cloud/asr/*` | **不存在** |
| `transcript` / `asr` 字段 | 云盘 article/list/detail **均无**（全量 40 条字段并集见 §3.1） |
| `/cloud/subtitle/translate` | 存在，但那是**机器翻译**已有字幕，不是识别 |
| 云笔记 `POST https://note.youdao.com/yws/mapi/third/audio2txt/asr` | 存在，**另一套**：multipart `file, duration, langType=zh-CHS, format=mp3, rate=16000[, scene=audioInNote]` → `{code, data:{result:[纯文本]}}`；**无时间戳**、有 `remainCount` 配额、需要 `YNOTE_*` cookie。**不适合做 LRC**。证据：`artifacts/web-yunting/ynote-web-main.60e5601dd4fd7691.js`（`audioService.audio2txt()` / `audio2txtRemain()`） |

所以：**云盘侧“转写”= “制作字幕” = `/cloud/file/subtitle/make`**，就这一个入口，没有隐藏的 AI 通道。

---

## 9. 如果不用云端的转写：替代方案（推荐）

云端 ASR 的三个硬伤：**只有中/英**、**结果不可复现/不可调参**、**批量与配额不可控**。

### 9.1 本地 ASR + 强制对齐（首选）

```
ffmpeg 抽 16k mono wav
  → FunASR paraformer-zh（或 Whisper large-v3 / faster-whisper）
  → 时间戳（FunASR 自带 timestamp；Whisper 用 word timestamps 或 WhisperX 对齐）
  → 断句（按标点 + 最大字数，如 20 字/行）
  → 生成标准 LRC：[mm:ss.xx]文本
  → 回填云端（二选一）
```

回填两种方式（都属“写”，批量前先小样本验证）：

1. **上传同名 .lrc**：`POST /cloud/file/batchUploadLRC`，multipart `nosFiles=<.lrc>` + `articleKeys=<articleKey>` + `columnKey` + `product=apollo`
   （`docs/03-static-analysis.md:458`；注意官方客服口径：非同名 lrc 会被改成音频名）。
2. **直接写字幕行**：`POST /cloud/subtitle/save`（结构对齐 `subtitle/detail` 的 `subtitleList`）。

本地方案的额外好处：可出 **srt/ass/双语**、可做 **热词表**（hanser 人名/梗）、可重跑、零边际成本。

### 9.2 云端只做“最后一公里”

如果只是想让笔/听力宝能**单句复读**，必须有 lrc；那就用本地 ASR 生成 lrc 再上传，
**完全不碰 `subtitle/make`**，从而绕开所有配额与语言限制。

### 9.3 云笔记 audio2txt（不推荐）

纯文本、无时间戳、还占云笔记的 180 分钟/月额度，做 LRC 需要另做对齐，等于多绕一圈。

---

## 10. 风险清单

| 风险 | 说明 | 缓解 |
|---|---|---|
| **误用 en 模型** | 库里 40 条 `audioLang` 全是 `en`，若调用时沿用 `audioLang` 或省略 `langType`，中文会变成 “What's its hamad?” 这类垃圾 | 永远显式 `langType=zh-CHS`；实测样本已证明这个坑真实存在 |
| **配额不明** | 无 remain 接口；批量 7482 分钟可能触发限流/拒绝，错误码未知 | 先 1 条 ≤10 分钟试跑，观察 `msg`/code；再逐步放量 |
| **重复发起** | UI 对 `lrcStatus=1` 的文件不再显示“制作字幕”；接口层是否幂等/是否覆盖未验证 | 先用 `lrcStatus==0` 过滤；重跑前先 `deleteLrc` |
| **结果会被覆盖** | `subtitle/save` 是整段回写，`删任务` 不删文件 | 每次 save 前备份 `subtitle/detail` 原文 |
| **加密 LRC** | `/apollo/lrc/articleKey` 返回 `encryptLrc`，无密钥 | 用 `subtitle/detail` 的明文 `subtitleList` |
| **接口是“客户端私有”** | 无公开文档、无版本承诺；参数/字段可能变（`isCreatingLrc` 已消失） | 全部封装成适配层，容忍字段缺失 |
| **ToS** | 逆向客户端接口用于自有账号的自动化，属灰区；**不要**用于他人账号或转售 | 仅本人账号、低频、失败即停 |
| **写操作不可逆** | `subtitle/make` 写库并可能计费；`batchUploadLRC` 会替换旧字幕 | 任何批量前先 dry-run + 单条验证 + 记录 articleKey 清单 |

---

## 11. 一句话总结

**能做**：云盘官方就有「制作字幕」的异步转写接口（`POST /cloud/file/subtitle/make`，`langType` 只有 `zh-CHS`/`en`，
返回 `taskId`，结果写成 LRC + 逐句 `startTs/endTs` 明文，落库后 `lrcStatus` 变 1），用现有 `DICT_*` cookie
不签名即可调用；**但**它不自动触发、配额与计费不透明、语言只有中英、结果质量不可控——
所以**最稳的做法是“本地 FunASR/Whisper + 对齐生成 LRC，再用 `batchUploadLRC` 回填”**，
把云端当成存储与分发，而不是识别引擎；若一定要用云端识别，先拿 1 条 10 分钟的样本人工试跑，确认没有配额墙再放量。

---

### 附：本文引用的关键证据位置

| 证据 | 路径:行 |
|---|---|
| 字幕生成接口（文档） | `docs/protocol/02-hardware-cloud-disk.md:145` |
| Article 字段模型 | `docs/protocol/02-hardware-cloud-disk.md:95-97` |
| 云听字幕接口族 | `docs/03-static-analysis.md:158-164` |
| APK `createLrc` 注解 | `artifacts/smali/wisdom/com/youdao/cloud/drive/net/api/CloudDriveApi.smali:384-430` |
| APK `getLrcTaskStatus` 注解 | 同上 `:1082-1119` |
| 批量/队列上限 | `artifacts/smali/wisdom/…/page/manager/CreateLrcManager.smali:714,745` |
| 5 秒轮询 | `artifacts/smali/wisdom/…/CreateLrcManager$startNextTask$2.smali:487` |
| `SUCCESS`/`FAIL` | `artifacts/smali/wisdom/…/CreateLrcManager$startNextTask$2$2$1.smali:393,405` |
| 语言枚举 | `artifacts/smali/wisdom/…/net/entity/cloud/LrcLanType.smali:86-107` |
| Web 接口定义 + 注释 | `artifacts/web-yunting/app.04283ff2.js.map` → `src/services/urlConfig.js` |
| Web FormData + product | 同上 → `src/services/index.js` |
| 官方 FAQ（生成字幕路径/95.78%） | 同上 → `src/components/NavSider/components/useIntro/UseConfig.js` |
| 前端 make 参数 | `artifacts/yunting/hearing.462b20ca.js`（`langType/translate/columnKey/articleKey`） |
| 前端 detail 消费 | `artifacts/yunting/hearingDetail.5b0fee6c.js`（`data.subtitleList`/`data.trans`） |
| 云笔记 audio2txt | `artifacts/web-yunting/ynote-web-main.60e5601dd4fd7691.js` |
