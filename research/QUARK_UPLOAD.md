# 夸克网盘大文件上传方案（OpenList `/Quark`）

- 调研时间：2026-12-15（UTC）
- 目标：把本机录像/直播回放的单个 **1–5GB MP4** 稳定上传到夸克网盘，作为 6TB 网盘使用
- 环境：`clover-openlist`（镜像 `clover-openlist:4.2.10-ydc3`），OpenList `v4.2.10 (Commit: 7c26f10-ydc3)`，API 监听 `127.0.0.1:5244`，数据库 `/home/ubuntu/CloverCloud/data/openlist/data.db`
- 结论依据：本机账户配置只读检查、WebDAV/API 实测、OpenList 上游源码对照；实际大文件未做 1–5GB 端到端测试（仅做 2MB 探测，见 §8）

## 0. 结论速览

1. **最稳妥、建议立即采用的是 OpenList 的分片 API：`/api/fs/multipart/*`**。先登录拿 token，按 10MiB 分片上传，携带文件 MD5/SHA1，最后 `complete`；支持同一路径/大小/哈希的 30 分钟内断点续传。
2. **WebDAV `/dav/Quark` 目前是“可读不可写”**：
   - `PROPFIND`、`GET`、Range `206` 都正常；
   - `PUT` / `MKCOL` 返回 `403`，因为当前 admin 用户缺少 `webdav_manage` 权限。不是路径不存在，也不是夸克不挂载。
   - 即使打开该权限，WebDAV 仍是单请求上传、没有客户端分片/续传，且公开入口 Nginx 限制单请求 95MB，**不适合 1–5GB 文件**。
3. **公开域名入口有硬限制**：`openlist.xsanye.cn` 的 Nginx `client_max_body_size 95m`。因此经公开域名调用 `/api/fs/put` 或 `/api/fs/form` 上传 1–5GB，单请求会先被 Nginx 挡掉；`/api/fs/multipart` 的每个 10MiB 分片则可以通过。
4. **本机直连 `127.0.0.1:5244` 可以绕过 Nginx 95MB 限制**，但 1–5GB 单请求上传依然没有断点续传；本方案统一推荐走分片 API。
5. **夸克账户容量已确认**：直接读取 `/member` 得到 `SUPER_VIP`，总容量 **6,597,069,766,656 bytes = 6.0 TiB**，已用 1.869 TiB，剩余 4.131 TiB（调研时点）。当前 OpenList API 响应里**看不到**容量，因为两个 `hide_storage_details*` 设置都是 `true`；驱动本身支持读取容量。
6. **Youdao `/Youdao` 不适合做 1–5GB MP4 中转**：现有本机有道上传脚本注释明确写着有道单文件上限约 200MB（脚本按 180MB 留余量），且本分支的 YoudaoCloud 驱动没有 HttpDirect 能力。它继续做 MP3 库可以，不适合目标文件。

---

## 1. 环境与现状

### 1.1 存储配置（`x_storages`）

只读查询 `x_storages`，cookie 只确认存在，**没有输出其值**：

| id | mount_path | driver | status | webdav_policy | addition 关键字段（脱敏） |
|---:|---|---|---|---|---|
| 4 | `/Quark` | `Quark` | `work` | `native_proxy` | `cookie` 存在（值不输出）；`root_folder_id=0`；`use_transcoding_address=false`；`only_list_video_file=false` |
| 11 | `/Youdao` | `YoudaoCloud` | `work` | `302_redirect` | `cookie` 存在（值不输出）；`direct_link=true`；`sign=false` |

- `/Quark` 使用 cookie 型 Quark 驱动，对应 OpenList 源码中的 `drivers/quark_uc`（`config.Name = "Quark"`），不是 `quark_open` 的开放平台 OAuth 驱动。
- 当前 `addition` 里没有上传线程数、分片大小、超时时间等可调项；上传行为由驱动实现和 OpenList 服务端设置决定。
- `/Youdao` 使用本分支的 `YoudaoCloud` 驱动；本次未做写入测试。

### 1.2 当前账号与 WebDAV 权限

`x_users` 中 admin 的权限位：

- `permission = 29183`，二进制位 0–8 与 12–14 已开启；
- 第 8 位 `webdav_read = 1`，因此 WebDAV **读**可用；
- 第 9 位 `webdav_manage = 0`，因此 WebDAV 的 `PUT`/`MKCOL`/写操作被拒绝。

这与 OpenList 源码一致：WebDAV 写方法在认证阶段会检查 `CanWebdavManage`，失败直接返回 403（见 §9 源码链接）。

> 另外：`credentials.env` 中的 `MUSICDL_WEBDAV_USER` 是 `music`，其 base_path 是 `/local/music`，所以用它访问 `/dav/Quark/` 得到的是 `404`；本次 WebDAV 探测使用 `OPENLIST_ADMIN_*` 账号成功读取。`x_users` 里另有一个仅挂 `/Quark` 的 `music-quark` 用户，且权限位包含 WebDAV 管理，但 `credentials.env` 没有其密码，本次未尝试登录；如确实需要 WebDAV 写，可考虑使用这个专用账号或在用户权限中单独为上传账号开启 WebDAV 管理（本次未修改任何权限）。

### 1.3 服务端分片设置

`x_setting_items` / `/api/public/settings` 只读确认：

| 设置 | 值 |
|---|---|
| `multipart_enabled` | `true` |
| `multipart_chunk_size` | `10`（单位 MiB；服务端 ceiling 10MiB，客户端可请求更小但最小 1MiB） |
| `hide_storage_details` | `true` |
| `hide_storage_details_in_manage_page` | `true` |
| 容器临时目录 | 配置 `temp_dir=data/temp`，映射到宿主 `/home/ubuntu/CloverCloud/data/openlist/temp`；分片 ring 文件在 `temp/multipart` |

`multipart` 是 OpenList 本分支的服务端分片功能：分片先写入 OpenList 的 ring 临时文件，再由后台流水线按夸克驱动的 multipart 方式上传到夸克。**它不是夸克直连，也不要求本机保存整个 5GB 文件**（窗口上限 8 个分片）。

---

## 2. WebDAV `/dav/Quark` 实测

测试使用 `OPENLIST_ADMIN_USER` / `OPENLIST_ADMIN_PASSWORD`（来自 `credentials.env`，不输出值）。

| 请求 | 结果 |
|---|---|
| `OPTIONS /dav/Quark/` | HTTP `200`，返回 `DAV: 1, 2` |
| `PROPFIND /dav/Quark/`（Depth: 1） | HTTP `207`，约 1.47s，能列出 Quark 根目录文件/目录 |
| `PROPFIND /dav/`（Depth: 1） | HTTP `207`，可看到 `/dav/Quark/`、`/dav/Youdao/` 等挂载点 |
| `GET` 已有文件 | HTTP `200`，内容正常 |
| `Range: bytes=0-99` | HTTP `206`，`Accept-Ranges: bytes`，返回 `Content-Range` |
| `MKCOL /dav/Quark/_upload_probe_...` | HTTP `403`，未创建目录 |
| `PUT` 2MB 随机文件到上述目录 | HTTP `403`，约 0.011s，未上传任何字节 |

### 原因

不是 OpenList 的 WebDAV 实现不支持 `PUT`：上游 `server/webdav/webdav.go` 明确实现了 `PUT`/`MKCOL`，但 `server/webdav.go` 在请求进入 handler 前有：

```go
if (c.Request.Method == "PUT" || c.Request.Method == "MKCOL") && !user.CanWebdavManage() {
    c.Status(http.StatusForbidden)
    c.Abort()
    return
}
```

当前 admin 的 `webdav_manage=0`，所以 403。要用 WebDAV 写入，需要改用户权限；本次按只读要求没有修改。

### 为什么仍不建议用 WebDAV 传 1–5GB

即使打开 `webdav_manage`，WebDAV 方案仍有以下问题：

- `PUT` 是单个 HTTP 请求，OpenList 侧没有 WebDAV 分片/断点续传；网络中断就得从头再次发送。
- 公开域名 Nginx 限制单请求 body 95MB（见 §3.4），1–5GB 的 `PUT` 会直接 `413`（本地 `127.0.0.1` 可绕过，但会失去分片保护）。
- WebDAV `handlePut` 构造的对象没有 `X-File-Md5`/`X-File-Sha1` 这类头部入口，夸克驱动的哈希只能由服务端重新读流计算，可能触发整文件缓存，增加耗时和磁盘占用。
- WebDAV 客户端通常不会主动做 30 分钟会话续传。

**结论：`/dav/Quark` 适合只读访问、下载和 302 播放；不适合作为目标上传通道。**

---

## 3. OpenList API 能力与实测

### 3.1 登录与鉴权

- 登录：`POST /api/auth/login`，JSON `{ "username": "...", "password": "..." }`，返回 `data.token`。
- 后续 API：`Authorization: <token>`（注意：**不是** `Bearer <token>`，实测如此）。
- token 仅保存在临时变量/临时文件中，本次不输出，也不写入文档。

### 3.2 探测结果汇总

| 请求 | 结果 | 备注 |
|---|---|---|
| `POST /api/auth/login` | `200` | 拿到 token，未输出 |
| `POST /api/fs/list` + `/Quark` | `200` | `write: true`，`provider: "Quark"`，可列目录 |
| `POST /api/fs/get` + `/Quark` | `200` | 元数据正常，`hashinfo: "null"`，响应不含 `mount_details` |
| `POST /api/fs/mkdir` + `/Quark/_upload_probe_...` | `200` | 创建临时目录成功，约 1.21s |
| `PUT /api/fs/put` 2MB | `200`，约 4.95s | 上传成功，返回 `code:200` 和 `message:"success"`；文件大小 2,097,152 |
| `PUT /api/fs/multipart/chunk` 2×1MB | 每个 `200`，约 5–7ms | 本地写 ring 文件，快；完整链路耗时看 `complete` |
| `POST /api/fs/multipart/complete` | `200`，约 1.43s | 测试文件与先前文件内容相同，触发夸克秒传，故很快 |
| `GET /api/fs/get` 上传后文件 | `200` | 大小 2,097,152；`hashinfo: "null"` |
| WebDAV `GET` 下载测试文件 | `200`，2,097,152 bytes | 与本地 MD5 完全一致 |
| `POST /api/fs/remove` 删除测试文件/目录 | `200` | 清理成功；根目录确认无 `_upload_probe_*` 残留 |
| `POST /api/fs/get_direct_upload_info` Quark | `code:500, message:not implement` | 该通道无客户端直传信息，`HttpDirect` 不可用 |

### 3.3 分片 API 的关键语义（实测 + 源码）

接口：

- `POST /api/fs/multipart/init`
  - 请求头：`File-Path`（**URL-encoded**）、`X-File-Size`（必填，字节数）、`X-Chunk-Size`（可选，建议 10MiB）、`Content-Type`、`Last-Modified`、`Overwrite`、`X-File-Md5`、`X-File-Sha1`、`X-File-Sha256`
  - 返回：`upload_id`、`state`、`chunk_size`、`total_chunks`、`received`、`resumed`
- `PUT /api/fs/multipart/chunk`
  - 请求头：`X-Upload-Id`、`X-Chunk-Index`，body 为对应分片字节；`Content-Type: application/octet-stream`
  - 分片幂等；成功时 `code:200`；窗口满返回 `429`，同片并发在途返回 `409`；这两种情况应退避后重试
- `POST /api/fs/multipart/complete`
  - 请求头：`X-Upload-Id`；等待后台流水线把已收分片推给夸克并完成提交
  - 只有在分片齐全时才会真正等待；齐备前会报 `cannot complete: X of Y bytes received`
- `GET /api/fs/multipart/status`
  - 可用 `?upload_id=...`，或 `?path=/Quark/...&size=...` 查找因断网丢失 `upload_id` 的会话
  - 可看 `state`、`received`、`storage_progress`

状态与续传：

- 会话默认 **30 分钟无活动过期**（滑动 TTL），过期或 OpenList 重启后会话丢失（session 为内存态；ring 文件会清理）。
- 同一用户、同一路径、同一大小再次 `init` 时：
  - 状态 `receiving`：必须提供至少一种共同哈希且一致，才会返回原会话并续传；
  - 状态 `failed_retriable`：会无条件复用，但客户端需要**从分片 0 重新发送**；
  - 状态 `completed` / 无哈希：会丢弃旧会话、开新会话（即重新上传；夸克侧若有相同 MD5/SHA1 可能秒传）。
- 分片窗口最多 8 个槽位（默认 chunk 10MiB，即每会话约 80MiB ring 文件），支持乱序/并发，但客户端要处理 `429`；顺序发送是保守可靠的做法。
- 不提供“OpenList 重启后继续上次分片”的持久化；恢复只覆盖同一服务进程内的 30 分钟。

### 3.4 超时与公开入口限制

- 本地直连 `http://127.0.0.1:5244`：没有经过 Nginx，单请求不受 95MB 限制；但仍建议用 multipart。
- 公开入口（`openlist.xsanye.cn`、`us.openlist.xsanye.cn`）的 Nginx 配置 `/etc/nginx/conf.d/clovercloud.conf`：
  - `client_max_body_size 95m;`
  - `/` 与 `/dav`：`proxy_request_buffering off`、`proxy_read_timeout 3600s`、`proxy_send_timeout 3600s`
  - `client_body_timeout 120s`（相邻读取间隔，不是总时长）
  - `limit_req zone=clover_general ... rate=30r/s`，突发过高可能 `429`
- 所以：**公开入口上，`/api/fs/put` 或 `/api/fs/form` 不能用于 1–5GB 单请求**，会先被 Nginx 返回 `413`；multipart 每片 10MiB，位于 95MB 之下，可以通过。
- 域名 `openlist.xsanye.cn` 当前解析到 `47.80.23.1`，处于直连 Nginx 配置，不依赖 Cloudflare 代理；限制以 Nginx 为准。
- 控制面请求（夸克 preupload/hash/auth）在 OpenList `base.RestyClient` 中默认有 30s 超时；实际上传 part 使用 `base.HttpClient` 并受请求 context 控制，不是同一 30s 控制面超时。客户端不要把 `complete` 的读超时设得太短，测试脚本建议给到 7200s。
- 公开入口 3600s 代理读超时对 multipart 的风险较小：客户端发送分片时会受 8 槽窗口反压，等全部分片发送完时，后台通常只剩最后一个窗口未推完；但如果在秒传/网络异常时 `complete` 等待过久，仍应按 `status` 查询而不是盲目重试。

### 3.5 夸克驱动的上传实现（源码对照）

OpenList `Quark` 驱动（`drivers/quark_uc`）的 `Put` 流程：

1. 读取 `X-File-Md5` / `X-File-Sha1`（由 OpenList 请求头传入）；
2. 如果没有提供哈希，会用 `CacheFullAndWriter` **把整个流缓存**后再计算 MD5/SHA1；对 5GB 文件会显著增加本地磁盘/内存占用和耗时；
3. 调用夸克 `/file/upload/pre` 预上传；
4. 调用 `/file/update/hash` 提交哈希，若夸克判定秒传则直接结束；
5. 否则按预上传返回的 partSize 顺序上传分片，每个 part 失败最多重试 3 次，指数退避；
6. 上传完调用 `/file/upload/finish`。

另外：

- 夸克驱动 `NoOverwriteUpload = true`。目标文件已存在时，OpenList 会先把旧文件改名为 `<name>.openlist_to_delete`，再上传新文件；成功后删除临时旧文件，失败则尝试恢复旧文件。所以**覆盖上传是可行的**，但要求账号有重命名/删除权限；如果设置 `Overwrite: false` 且目标存在，会返回 `file exists`。
- 夸克驱动的 `GetDetails` 使用 `/member` 读取 `total_capacity` / `use_capacity`；但当前 OpenList 的两个 `hide_storage_details*` 设置把响应中的 `mount_details` 隐掉了，因此 `/api/fs/list`、`/api/fs/get` 看不到容量。
- 驱动没有在插件层设置单文件大小限制；1–5GB 是否会被夸克拒绝主要取决于夸克账号权益，本账号 6TiB 总容量、1–5GB 单文件不会触顶。

### 3.6 为什么不用夸克直连 API

- 需要自己维护 cookie、预上传、鉴权、part 上传、complete 和 cookie 刷新；OpenList 驱动已经封装了这些逻辑。
- 夸克接口的签名/鉴权字段会变化，直接调用更脆弱；OpenList 的 `Put` 会处理 `__puus` 等 cookie 更新。
- 本次已经确认 OpenList 的 multipart 通道工作正常，且在 2MB 测试中完成了上传、下载校验和删除；因此没有理由绕过 OpenList。

---

## 4. 夸克账户容量确认

### 4.1 实际账号数据

从 `data.db` 取出 Quark 存储的 cookie（未输出）后，只读调用：

```text
GET https://drive.quark.cn/1/clouddrive/member
    ?pr=ucpro&fr=pc&fetch_subscribe=false&_ch=home&fetch_identity=false
```

2026-12-15 的响应：

| 字段 | 值 |
|---|---:|
| `member_type` | `SUPER_VIP` |
| `total_capacity` | 6,597,069,766,656 bytes = **6.0 TiB**（通常宣传的“6TB”） |
| `use_capacity` | 2,054,773,880,733 bytes = 1.869 TiB |
| 剩余 | 4,542,295,885,923 bytes ≈ **4.131 TiB** |
| 已用比例 | 约 31.15% |

验证命令（cookie 用占位符，不要写进脚本/日志）：

```bash
curl -fsS \
  'https://drive.quark.cn/1/clouddrive/member?pr=ucpro&fr=pc&fetch_subscribe=false&_ch=home&fetch_identity=false' \
  -H 'Cookie: <QUARK_COOKIE>' \
  -H 'Referer: https://pan.quark.cn' \
  | jq '{member_type:.data.member_type,total:.data.total_capacity,used:.data.use_capacity}'
```

这是**只读诊断**；不建议用直连 cookie 做上传，因为 OpenList 驱动会同步刷新 cookie，而直接请求不会把刷新结果写回 OpenList。

### 4.2 为什么 OpenList API 看不到 6TB

- `/api/fs/list` 返回的 `data` 键为：`content`、`header`、`provider`、`readme`、`total`、`write`、`write_content_bypass`；没有 `mount_details`。
- `/api/fs/get` 也没有 `mount_details`；并且 `hashinfo` 对 Quark 文件是 `"null"`。
- 原因：`x_setting_items` 中 `hide_storage_details=true` 且 `hide_storage_details_in_manage_page=true`。上游代码中只有把这两个设置关闭，`dir` 响应/管理页才会调用驱动的 `GetDetails` 并带上 `mount_details`。
- 按只读要求，本次**没有修改设置**。当前能确认容量是因为 §4.1 的直接 `/member` 查询，而不是 OpenList API 响应。

### 4.3 单文件上限

公开资料对夸克 88VIP/会员常见权益的描述包含 6T 总量与 200GB 单文件上传上限（例如 [飞牛社区相关讨论](https://club.fnnas.com/forum.php?mod=viewthread&ordertype=1&tid=58714)）。本账号 `/member` 只返回容量和会员类型，不返回单文件上限字段。**对 1–5GB MP4 来说，即使按 200GB 单文件上限计算也远未触顶**；真正需要关注的是总容量和上传稳定性。

---

## 5. Youdao `/Youdao` 是否可作中转

只读探测结果：

- 挂载：`/Youdao`，driver `YoudaoCloud`，`status=work`，`webdav_policy=302_redirect`。
- `PROPFIND /dav/Youdao/`（admin）：HTTP `207`，可读。
- `POST /api/fs/list` + `/Youdao`：HTTP `200`，`write: true`；能看到 `hanser直播回放`、`hanser直播回放_MP3` 等目录，现有内容主要是 MP3。
- `get_direct_upload_info` 对 `/Youdao` 也返回 `not implement`。
- WebDAV 写入同样受 admin 缺少 `webdav_manage` 影响；本次按要求未修改权限，也未对 Youdao 做写入测试。
- 本仓库现有有道上传脚本 `tools/mp3lib.py` 使用 `https://hardware-cloud-disk.youdao.com/cloud/file/batchUpload`，`tools/mp3_archive.py:44` 明确注释：`MAX_BYTES = 180 * 1024 * 1024  # Youdao mp3 cap is 200MB`。这说明有道侧的单文件上传上限约 200MB（现有 MP3 流程按 180MB 留余量）。

结论：

- **1–5GB 的 MP4 不能直接作为单个文件放入 Youdao**，会超过现有脚本所依据的 200MB 上限；拆成几十个 <200MB 片段再中转，会引入改名、拼接、幂等等额外复杂度，且 Quark 驱动 `Copy` 返回 `NotSupport`，没有现成的“中转后原样合成”链路。
- YoudaoCloud 驱动面向的是有道云笔记/云盘条目（列/文章、`batchUpload`），本分支没有给它的 HttpDirect/大文件分片支持。它继续用于 MP3 归档没问题，但**不建议作为 1–5GB MP4 的中转站**。
- 更好的“中转”就是 OpenList multipart 自身的本地 ring 窗口：按 10MiB 分片暂存、后台持续推夸克，不需要经过 Youdao。

---

## 6. 推荐上传方案（可执行）

### 6.1 通道选择

| 通道 | 当前可用性 | 大文件/分片/续传 | 建议 |
|---|---|---|---|
| WebDAV `PUT` `/dav/Quark` | 当前 `403`（缺 `webdav_manage`） | 单请求、无分片、无续传 | 不推荐；只适合读/下载/播放 |
| `PUT /api/fs/put` | 可用（本机/小文件） | 单请求、无续传；公开入口 >95MB 会被 Nginx 挡 | 仅用于小文件或本机且能接受单请求时 |
| `PUT /api/fs/form` | 可用（前端表单） | 单请求、无续传；同样受 95MB 限制 | 不推荐用于 1–5GB |
| `/api/fs/multipart/*` | 可用，本次实测通过 | 10MiB 分片、窗口反压、30 分钟内可续传 | **首选** |
| 夸克直连 API | 未采用 | 需自建完整上传链路 | 不推荐，除非 OpenList 不可用 |

**首选命令链路**（全部走本机回环）：

```text
本地 MP4
  └─(10MiB HTTP 分片)─> OpenList /api/fs/multipart
                            └─(ring 窗口最多 8 片)─> Quark 驱动
                                                      └─(夸克 /file/upload/*)─> 夸克网盘
```

### 6.2 目录与命名

推荐目录结构：

```text
/Quark/hanser直播回放_MP4/YYYY-MM-DD.mp4
```

例如：

```text
/Quark/hanser直播回放_MP4/2026-12-15.mp4
```

细节建议：

- 目录名固定为 `hanser直播回放_MP4`；年月日使用 4 位年、2 位月/日，补零，便于字典序排序。
- 同一天有多场时：
  - `/Quark/hanser直播回放_MP4/YYYY-MM-DD_HHMM_标题.mp4`；或
  - `/Quark/hanser直播回放_MP4/YYYY/YYYY-MM-DD.mp4`（文件多时按年再分一层，仍保持日期可排序）。
- 避免 `: / \ * ? " < > |`、控制字符、首尾空格和结尾的 `.`；标题尽量简短。中文/空格都可以，但放在 HTTP `File-Path` 头里必须 URL-encode 一次。
- 直接使用最终文件名上传即可；OpenList 的 multipart 会话在 `complete` 前不会在 Quark 中生成最终文件。若希望更保守，可先传 `*.tmp`，校验后再用重命名移动接口改成正式名（但会增加一次重命名操作，非必需）。

### 6.3 上传前

1. 确认本地文件完整、可播放；记下 `size`、`md5`、`sha1`（大文件用一遍流式计算，不要开多个进程重复读盘）。
2. 确认目标目录存在（用 `/api/fs/mkdir`；已存在时按接口返回处理或忽略 “already exists” 类错误）。
3. 确认 OpenList 正常、磁盘空间足够（本机调研时 `/` 可用约 28GB；multipart 每会话 ring 约 80MiB，但**如果客户端不提供哈希，夸克驱动会整文件缓存**，因此务必带 `X-File-Md5`/`X-File-Sha1`）。
4. 对 1–5GB 首次批量任务，建议先用一个 100MB–1GB 文件做冒烟测试，确认跨多个 Quark part 的上传正常；本次只做了 2MB 探测，这是剩余未验证项。

### 6.4 上传参数与并发

- 分片：使用服务端返回的 `chunk_size`；默认建议请求 `10MiB`（`10*1024*1024`）。5GB 约 512 片，5GB 末片按实际大小。
- 请求方式：
  1. `init`（带 size、哈希、`Overwrite`、`Content-Type: video/mp4`）
  2. 按 `received` 跳过已收分片，其余逐片 `PUT /chunk`
  3. 全部成功（`code=200`）后 `complete`
  4. 用 `status` 和 `/api/fs/get` 验证
- 并发：
  - 单文件内可顺序发送；保守可靠。若想快一点，可并发 2–4 片，但必须处理 `429`（窗口满）和 `409`（同片在途），不要无上限开线程。
  - 多文件之间建议串行，或最多 2 个文件并行；每个会话会占用约 80MiB ring 和夸克上传连接，且夸克侧上传本身是逐 part 的。
- 重试：
  - 分片请求遇到网络错误、`409`、`429`、5xx 时指数退避重试；同一分片幂等，可安全重发。
  - 不要把 2xx 但 JSON `code != 200` 当作成功。
  - 会话失败后，重跑同一 `init`（同路径、同大小、同 MD5/SHA1）是恢复入口；如果窗口/会话过期或 OpenList 重启，则从 0 重新上传。
  - 夸克驱动内部对每个 part 还有 3 次退避重试；外层重试主要保护 OpenList 到客户端的连接。
- 超时：
  - 客户端 `complete` 读超时建议至少 1–2 小时；本地直连不要设短 `--max-time`。
  - 走公开域名时，用分片 API，不要用单请求 PUT；公开入口 Nginx `client_max_body_size 95m`。
  - 如果客户端只能发单请求且必须走公开域名，5GB 方案不可行，需要先改 Nginx（不建议），或改走本机回环。
- `As-Task`：`/api/fs/put` 支持 `As-Task: true` 返回任务；但当前配置 `tasks.upload.task_persistant=false`、`max_retry=0`，任务不持久且不自动重试，不能替代 multipart 的续传。multipart 本身的后台流水线不依赖 `As-Task`。
- 覆盖：默认 `Overwrite: true` 会走夸克驱动的旧文件改名/替换逻辑。要防止覆盖已有日期文件，设置 `Overwrite: false`；如目标已存在，上传前会报错。

### 6.5 如何验证上传成功

按强度从低到高：

1. **API 元数据**：`POST /api/fs/get` 返回 `code:200`，`data.size` 等于本地字节数，`data.name` 正确；`POST /api/fs/list`（`refresh: true`）能看到同一文件。
2. **会话状态**：`GET /api/fs/multipart/status?upload_id=...` 为 `state=completed`，`storage_progress=100`；注意 API 的 `hashinfo` 对 Quark 是 `"null"`，不能从 OpenList 元数据里读 MD5。
3. **WebDAV 读取**：用 admin 账号 `GET`/`HEAD` 该文件；验证 `200`/`206`、`Content-Length`。
4. **抽样校验**：WebDAV 支持 Range（实测 `206`）。下载头尾各 1MB，与本地 `cmp`，可快速发现截断/明显损坏。
5. **完整校验**：对重要文件用 WebDAV 下载整文件后对比 MD5/SHA1（会消耗下载流量；5GB 需要较长时间）。
6. **业务验证**：在播放器里打开 Quark 文件，确认能播放、时长正确、音频与视频正常。

本次 2MB 测试采用了 1 + 3 + 5 的组合：API 列表、WebDAV 下载、MD5 对比；均通过。

---

## 7. 示例

> 以下所有凭据都用占位符或环境变量。不要把真实密码、token、cookie 写进脚本、命令历史或日志；不要把 `curl -v` 的 Authorization/Cookie 输出贴出来。

### 7.1 登录与创建目录

```bash
export OPENLIST_URL='http://127.0.0.1:5244'
export OPENLIST_USER='<admin-user>'
export OPENLIST_PASSWORD='<admin-password>'

LOGIN_BODY='{"username":"'"$OPENLIST_USER"'","password":"'"$OPENLIST_PASSWORD"'"}'
TOKEN=$(curl -fsS -X POST "$OPENLIST_URL/api/auth/login" \
  -H 'Content-Type: application/json' \
  --data "$LOGIN_BODY" | jq -r '.data.token')
unset LOGIN_BODY
[ -n "$TOKEN" ] || { echo 'login failed' >&2; exit 1; }

curl -fsS -X POST "$OPENLIST_URL/api/fs/mkdir" \
  -H "Authorization: $TOKEN" \
  -H 'Content-Type: application/json' \
  --data "$(jq -nc --arg p '/Quark/hanser直播回放_MP4' '{path:$p}')" \
  | jq '{code,message}'
```

### 7.2 小文件或本机直连：`/api/fs/put`

这个例子**只适合小文件，或在 `127.0.0.1` 本机直连时使用**；经公开域名 >95MB 会被 Nginx 返回 413。

```bash
FILE='2026-12-15.mp4'
DEST='/Quark/hanser直播回放_MP4/2026-12-15.mp4'

# File-Path 只编码一次；服务端会 PathUnescape 一次
ENC=$(python3 - <<'PY' "$DEST"
import sys, urllib.parse
print(urllib.parse.quote(sys.argv[1], safe='/'))
PY
)
SIZE=$(stat -c %s "$FILE")
MD5=$(md5sum "$FILE" | cut -d' ' -f1)
SHA1=$(sha1sum "$FILE" | cut -d' ' -f1)

curl -sS --max-time 0 -X PUT "$OPENLIST_URL/api/fs/put" \
  -H "Authorization: $TOKEN" \
  -H "File-Path: $ENC" \
  -H "X-File-Size: $SIZE" \
  -H "X-File-Md5: $MD5" \
  -H "X-File-Sha1: $SHA1" \
  -H 'Content-Type: video/mp4' \
  -H 'Overwrite: true' \
  --data-binary @"$FILE" \
  | jq '{code,message}'
```

说明：`X-File-Md5`/`X-File-Sha1` 不但用于夸克秒传判断，也避免驱动先把 5GB 整文件重新缓存计算哈希。**对 1–5GB 不要省略这两个头。**

### 7.3 WebDAV 只读探测与 PUT（PUT 当前会 403）

```bash
set -a
. /home/ubuntu/CloverCloud/secrets/credentials.env
set +a

# 只读列目录
curl -sS -X PROPFIND -H 'Depth: 1' \
  -u "$OPENLIST_ADMIN_USER:$OPENLIST_ADMIN_PASSWORD" \
  "$OPENLIST_URL/dav/Quark/" | head

# 读取已有文件的一个 Range
curl -sS -I -u "$OPENLIST_ADMIN_USER:$OPENLIST_ADMIN_PASSWORD" \
  -H 'Range: bytes=0-99' \
  "$OPENLIST_URL/dav/Quark/_quarkprobe.mp3"

# 当前权限下会返回 403；不要用它跑 1–5GB 大批量任务
# curl -X PUT -u "$OPENLIST_ADMIN_USER:$OPENLIST_ADMIN_PASSWORD" \
#   --data-binary @2026-12-15.mp4 \
#   "$OPENLIST_URL/dav/Quark/hanser直播回放_MP4/2026-12-15.mp4"
```

按 `File-Path`/URL 路径处理中文和空格时，WebDAV 也要把路径段进行 URL 编码，不能直接把带空格的原始路径拼进 URL。

### 7.4 推荐：Python 分片上传脚本

保存为本地脚本（例如 `tools/quark_multipart_upload.py`；本次调研没有把它写入仓库，因为要求只新增本文档），只通过环境变量读取凭据：

```python
#!/usr/bin/env python3
"""
用法:
  export OPENLIST_URL='http://127.0.0.1:5244'
  export OPENLIST_USER='<admin-user>'
  export OPENLIST_PASSWORD='<admin-password>'
  python3 quark_multipart_upload.py /path/2026-12-15.mp4 \
      '/Quark/hanser直播回放_MP4/2026-12-15.mp4'
"""
import hashlib
import os
import posixpath
import sys
import time
from urllib.parse import quote

import requests

BASE = os.environ.get("OPENLIST_URL", "http://127.0.0.1:5244").rstrip("/")
USER = os.environ["OPENLIST_USER"]
PASSWORD = os.environ["OPENLIST_PASSWORD"]
CHUNK_HINT = 10 * 1024 * 1024       # 10MiB; 服务端上限默认也是 10MiB
READ_TIMEOUT = 7200                 # complete 可能较慢；不要用短超时


def login():
    r = requests.post(BASE + "/api/auth/login",
                      json={"username": USER, "password": PASSWORD}, timeout=30)
    r.raise_for_status()
    j = r.json()
    if j.get("code") != 200:
        raise RuntimeError(f"login failed: {j.get('message')}")
    return j["data"]["token"]


def api(method, endpoint, token, **kwargs):
    headers = dict(kwargs.pop("headers", {}))
    headers["Authorization"] = token
    return requests.request(method, BASE + endpoint, headers=headers,
                            timeout=(10, READ_TIMEOUT), **kwargs)


def parse(r):
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {"code": r.status_code, "message": r.text[:300]}


def one_pass_hashes(path):
    """一遍读取同时算 MD5/SHA1；不要开两个进程各读一遍 5GB 文件。"""
    md5 = hashlib.md5()
    sha1 = hashlib.sha1()
    size = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            md5.update(b)
            sha1.update(b)
            size += len(b)
    return size, md5.hexdigest(), sha1.hexdigest()


def ensure_dir(token, path):
    r = api("POST", "/api/fs/mkdir", token, json={"path": path})
    st, j = parse(r)
    if j.get("code") != 200 and "exist" not in str(j.get("message", "")).lower():
        raise RuntimeError(f"mkdir {path}: http={st} body={j}")


def missing_chunks(ranges, total):
    done = set()
    for a, b in ranges or []:
        done.update(range(int(a), int(b) + 1))
    return [i for i in range(total) if i not in done]


def main():
    src, dest = sys.argv[1], sys.argv[2]
    size, md5, sha1 = one_pass_hashes(src)
    token = login()

    parent = posixpath.dirname(dest)
    ensure_dir(token, parent)

    common = {
        # 服务端只做一次 PathUnescape；这里只 encode 一次
        "File-Path": quote(dest, safe="/"),
        "X-File-Size": str(size),
        "X-Chunk-Size": str(CHUNK_HINT),
        "Content-Type": "video/mp4",
        # 毫秒时间戳；服务端 getLastModified 按毫秒解析
        "Last-Modified": str(int(os.path.getmtime(src) * 1000)),
        "Overwrite": "true",
        "X-File-Md5": md5,
        "X-File-Sha1": sha1,
    }

    r = requests.post(BASE + "/api/fs/multipart/init",
                      headers={**common, "Authorization": token},
                      timeout=(10, 120))
    st, j = parse(r)
    if j.get("code") != 200:
        raise RuntimeError(f"init: http={st} body={j}")

    d = j["data"]
    uid = d["upload_id"]
    chunk_size = int(d["chunk_size"])
    total = int(d["total_chunks"])
    print(f"init: state={d['state']} resumed={d.get('resumed')} "
          f"chunk_size={chunk_size} chunks={total} bytes={size}")
    if d["state"] == "completed":
        print("session already completed")
        return

    # 已收分片无需重发；failed_retriable 时 received 为空，从 0 开始重传
    todo = missing_chunks(d.get("received"), total)
    with open(src, "rb") as f:
        for idx in todo:
            for attempt in range(1, 9):
                f.seek(idx * chunk_size)
                chunk = f.read(chunk_size)
                rr = requests.put(
                    BASE + "/api/fs/multipart/chunk",
                    headers={
                        "Authorization": token,
                        "X-Upload-Id": uid,
                        "X-Chunk-Index": str(idx),
                        "Content-Type": "application/octet-stream",
                    },
                    data=chunk,
                    timeout=(10, 600),
                )
                try:
                    jj = rr.json()
                except ValueError:
                    jj = {"message": rr.text[:200]}
                code = jj.get("code")
                if rr.status_code == 200 and code == 200:
                    break
                if (rr.status_code in (409, 429) or code in (409, 429)
                        or rr.status_code >= 500):
                    time.sleep(min(30, 2 ** min(attempt, 4)))
                    continue
                raise RuntimeError(f"chunk {idx}: http={rr.status_code} body={jj}")
            else:
                raise RuntimeError(f"chunk {idx}: retries exhausted")
            if idx == todo[-1] or idx % 10 == 0:
                print(f"sent chunk {idx + 1}/{total}")

    rr = requests.post(BASE + "/api/fs/multipart/complete",
                       headers={"Authorization": token, "X-Upload-Id": uid},
                       timeout=(10, READ_TIMEOUT))
    st, jj = parse(rr)
    if jj.get("code") != 200:
        raise RuntimeError(f"complete: http={st} body={jj}")
    print("complete:", jj["data"]["state"],
          "storage_progress=", jj["data"].get("storage_progress"))

    # 以 /api/fs/get 验证远程大小；必要时可再下载/抽样校验
    for _ in range(10):
        r = api("POST", "/api/fs/get", token, json={"path": dest})
        st, jget = parse(r)
        if jget.get("code") == 200 and jget["data"].get("size") == size:
            print("verify ok:", jget["data"]["name"], jget["data"]["size"])
            return
        time.sleep(2)
    raise RuntimeError("verify failed: remote size mismatch or file not visible")


if __name__ == "__main__":
    main()
```

使用注意：

- **不要打印 token/password**；脚本只打印状态、分片进度和大小。
- 运行中断后，30 分钟内用同一命令重跑即可尝试续传；请求会使用同一 `path/size/md5/sha1` 找到旧会话。
- 如果 OpenList 重启、会话过期或返回 `failed_permanent`，脚本会重新上传（覆盖目标文件）；需要重新确认上传时间。
- 生产化建议：把 `print` 写入本地日志、捕获 `complete` 读超时后改用 `GET /api/fs/multipart/status?upload_id=...` 查询，不要直接把异常当失败后立即重试。
- 若使用公开域名且 `complete` 被代理超时，**不要新建 upload_id 重来**：先查 `status`，若仍在处理就等待，若会话已丢失再重新 `init`。

### 7.5 上传后验证命令

```bash
# 1) API 元数据
curl -sS -X POST "$OPENLIST_URL/api/fs/get" \
  -H "Authorization: $TOKEN" \
  -H 'Content-Type: application/json' \
  --data "$(jq -nc --arg p '/Quark/hanser直播回放_MP4/2026-12-15.mp4' '{path:$p}')" \
  | jq '{code,message,data:.data|{name,size,is_dir,provider,hashinfo}}'

# 2) 列表刷新（可选）
curl -sS -X POST "$OPENLIST_URL/api/fs/list" \
  -H "Authorization: $TOKEN" \
  -H 'Content-Type: application/json' \
  --data "$(jq -nc --arg p '/Quark/hanser直播回放_MP4' \
    '{path:$p,page:1,per_page:100,refresh:true}')" \
  | jq '{code,total:.data.total,files:(.data.content//[])|map({name,size})}'

# 3) WebDAV 读回校验（大文件可先用 Range 抽头尾）
set -a; . /home/ubuntu/CloverCloud/secrets/credentials.env; set +a
URL_ENC=$(python3 - <<'PY' '/Quark/hanser直播回放_MP4/2026-12-15.mp4'
import sys, urllib.parse
print(urllib.parse.quote(sys.argv[1], safe='/'))
PY
)
curl -fsS -u "$OPENLIST_ADMIN_USER:$OPENLIST_ADMIN_PASSWORD" \
  "http://127.0.0.1:5244/dav$URL_ENC" | md5sum

# 4) 会话状态（upload_id 由脚本/日志提供；会话仅约 30 分钟）
# curl -fsS -H "Authorization: $TOKEN" \
#   "$OPENLIST_URL/api/fs/multipart/status?upload_id=<UPLOAD_ID>" | jq .
```

完整校验时用 `md5sum` / `sha1sum` 对比本地上传前计算的哈希。Quark 经 OpenList 列出的 `hashinfo` 为 `null`，不要期望在 `/api/fs/get` 里看到 MD5。

---

## 8. 本次探测的写操作与清理记录

为验证路径，做了最小化写探测，随后全部删除：

- 创建临时目录 `/Quark/_upload_probe_20261215T093005Z`；
- 通过 `/api/fs/put` 上传 `probe_2mb_api.bin`（2,097,152 bytes），HTTP `200`；
- 通过 `/api/fs/multipart/*` 上传 `probe_2mb_multipart.bin`（2,097,152 bytes，2 个 1MB 分片），HTTP `200`；
- 两个文件都通过 WebDAV 下载并核对 MD5，和本地 2MB 随机文件一致；
- 通过 `/api/fs/remove` 删除两个文件和临时目录，列表确认根目录无 `_upload_probe_*` 残留；
- 容器侧 `temp/multipart` 在清理后为空；未检查夸克网页回收站是否有 2MB 临时文件；
- WebDAV `MKCOL`/`PUT` 是 403，没有产生文件；
- 没有修改 OpenList 的存储配置、用户权限、隐藏容量设置或 Youdao 内容；没有修改仓库文件（本文件除外）。

**未做事项/剩余风险：**

- 未实际端到端上传 1–5GB 单文件；建议先用 100MB–1GB 文件做一次跨多 part 的冒烟测试。
- 未验证夸克单文件上限的具体数值；按本账号容量和公开 200GB 量级，1–5GB 不是瓶颈。
- 未验证夸克回收站/秒传计费细节；本次 2MB 残留不影响容量。
- 公开入口有 Nginx 95MB 单请求限制；**大批量 1–5GB 必须走 multipart（或本机回环），不要用 WebDAV 或 `/api/fs/put` 经公开域名直接传。**
- 会话在 OpenList 重启后丢失，不能跨重启断点续传；重跑脚本会重新开始，必要时用 `status?path=...&size=...` 先查找是否仍有旧会话。

---

## 9. 参考

- 本机 `data.db`：`x_storages`、`x_users`、`x_setting_items`（只读查询；未输出 cookie/密码/token）
- 本机 Nginx：`/etc/nginx/conf.d/clovercloud.conf`（`client_max_body_size 95m`、`proxy_read_timeout 3600s`、`proxy_request_buffering off`）、`/etc/nginx/conf.d/zz-dual-entry.conf`
- 本机配置：`/home/ubuntu/CloverCloud/data/openlist/config.json`（版本 `v4.2.10`、`temp_dir`、`multipart` 相关设置）
- OpenList Quark 驱动源码（上游 main；本机版本为 `-ydc3` 定制构建）：
  - [drivers/quark_uc/driver.go](https://github.com/OpenListTeam/OpenList/blob/main/drivers/quark_uc/driver.go)
  - [drivers/quark_uc/util.go](https://github.com/OpenListTeam/OpenList/blob/main/drivers/quark_uc/util.go)
  - [drivers/quark_uc/meta.go](https://github.com/OpenListTeam/OpenList/blob/main/drivers/quark_uc/meta.go)
- OpenList WebDAV 权限与实现：
  - [server/webdav.go](https://github.com/OpenListTeam/OpenList/blob/main/server/webdav.go)
  - [server/webdav/webdav.go](https://github.com/OpenListTeam/OpenList/blob/main/server/webdav/webdav.go)
- OpenList 分片上传实现：
  - [server/handles/multipart.go](https://github.com/OpenListTeam/OpenList/blob/main/server/handles/multipart.go)
  - [internal/multipart/session.go](https://github.com/OpenListTeam/OpenList/blob/main/internal/multipart/session.go)
  - [internal/multipart/window.go](https://github.com/OpenListTeam/OpenList/blob/main/internal/multipart/window.go)
- OpenList 上传入口：
  - [server/handles/fsup.go](https://github.com/OpenListTeam/OpenList/blob/main/server/handles/fsup.go)
  - [internal/fs/put.go](https://github.com/OpenListTeam/OpenList/blob/main/internal/fs/put.go)
- OpenList WebDAV 文档（WebDAV 管理权限说明）：[OpenList Docs - WebDAV](https://openlist-migration.official-docs.pages.dev/zh/guide/webdav)
- 本仓库有道单文件上限依据：`tools/mp3_archive.py:44`（`MAX_BYTES = 180 * 1024 * 1024  # Youdao mp3 cap is 200MB`）、`tools/mp3lib.py` 的 `upload_file()` / `batchUpload`
- 夸克 6T 会员权益参考（公开讨论）：[飞牛社区 - 飞牛挂载夸克网盘](https://club.fnnas.com/forum.php?mod=viewthread&ordertype=1&tid=58714)、[NodeSeek - 夸克 88VIP 权益](https://www.nodeseek.com/post-623310-1#1)
