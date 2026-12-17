# 夸克上传模块实现说明：`tools/ol_upload.py`

- 实现时间：2026-12-17（UTC）
- 目标：把 1–5GB 单文件（MP4）经 OpenList 分片上传到 `/Quark`，仅使用 Python 标准库（`http.client` + `urllib.parse`，无 `requests`）。
- 后续研究背景见 [`research/QUARK_UPLOAD.md`](QUARK_UPLOAD.md)。

## 1. 接口

```python
from ol_upload import upload   # sys.path 需要包含 tools/

res = upload(
    local_path,                 # 本地文件路径（str / Path）
    remote_path,                # 例如 /Quark/hanser直播回放_MP4/2026-12-17.mp4
    overwrite=False,            # False：远端已存在则 init 拒绝；True：替换
    log=print,                  # 日志回调；不会收到密码或 token
)  # -> dict
```

成功返回包含：

- `ok`（恒为 `True`）、`remote_path`、`size`、`upload_id`
- `chunk_size`、`total_chunks`、`sent_chunks`、`skipped_chunks`、`resumed`
- `md5`、`sha1`、`sha256`、`verified`、`remote_size`、`provider`
- `hash_sec`、`transfer_sec`、`elapsed_sec`、`throughput_mib_s`

失败抛 `OpenListUploadError`，异常带 `upload_id`、`http_status`、`snapshot`；可拿 `upload_id` 查
`GET /api/fs/multipart/status?upload_id=...`。同一路径/大小/哈希在会话 30 分钟 TTL 内重跑，可由
`init` 的 `received` 恢复；OpenList 重启后会话丢失，只能重传。

### 凭据与鉴权

- 默认读取 `/home/ubuntu/CloverCloud/secrets/credentials.env` 的 `OPENLIST_ADMIN_USER` / `OPENLIST_ADMIN_PASSWORD`。
- 可用环境变量覆盖：`OPENLIST_ADMIN_USER`、`OPENLIST_ADMIN_PASSWORD`（同时兼容 `OPENLIST_USER` / `OPENLIST_PASSWORD`），
  API 地址可用 `OPENLIST_URL`（默认 `http://127.0.0.1:5244`），凭据文件可用 `OPENLIST_CREDENTIALS_FILE` 覆盖。
- 登录 `POST /api/auth/login` 后，后续请求使用 `Authorization: <token>`（不是 `Bearer`）；401 时自动重新登录并重发当前请求。
- 凭据、cookie、token 均不打印。

## 2. 上传流程

1. 校验本地非空普通文件；先登录；一遍读取同时算 size / MD5 / SHA1 / SHA256。
2. 自动对目标父目录调用 `POST /api/fs/mkdir`（已存在按成功处理；顶层挂载目录不重复创建）。
3. `POST /api/fs/multipart/init`，请求头：
   - `File-Path`（URL-encode 一次）、`X-File-Size`、`X-Chunk-Size: 10485760`
   - `X-File-Md5`、`X-File-Sha1`、`X-File-Sha256`
   - `Content-Type: video/mp4`、`Overwrite: false/true`、`Last-Modified`（毫秒）
4. 使用服务端返回的 `chunk_size`，按 `received` 区间跳过已收分片；
   `PUT /api/fs/multipart/chunk` 发送其余分片（`X-Upload-Id`、`X-Chunk-Index`）。
   `409`（同片在途）/`429`（窗口满）/5xx/网络错误指数退避重试，最多 30 次。
5. `POST /api/fs/multipart/complete`（读超时 7200s）；中断或失败时查
   `GET /api/fs/multipart/status?upload_id=...` 并把会话状态写入日志/异常。
6. 先用 `POST /api/fs/list`（`refresh: true`）刷新父目录缓存，再用 `POST /api/fs/get`
   校验远端 `size` 与本地完全一致；最多重试 15 次。

`init` 的 `Overwrite=false` 已足以阻止覆盖；`Overwrite=true` 依赖夸克驱动
`NoOverwriteUpload` 的旧文件改名/替换逻辑。分片窗口为 8 片（10MiB 时约 80MiB），
客户端顺序发送即可，不需要也不应无上限并发。

## 3. CLI

```bash
# 正常上传
python3 tools/ol_upload.py /path/2026-12-17.mp4 \
    /Quark/hanser直播回放_MP4/2026-12-17.mp4

# 覆盖已有远端文件
python3 tools/ol_upload.py local.mp4 /Quark/.../2026-12-17.mp4 --overwrite

# 自测：生成 /tmp 随机文件，上传、校验、删除远端文件及空目录
python3 tools/ol_upload.py --smoke --smoke-size-mb 16
python3 tools/ol_upload.py --smoke --smoke-size-mb 300 \
    --smoke-remote /Quark/_probe_ol/300mb.bin
```

- 正常模式 stdout 输出结果 JSON，进度走 stderr。
- `--smoke` 默认 16MiB，默认目标 `/Quark/_probe_ol/smoke_<n>mb_<utc>.bin`；成功后才执行远端清理。
  失败时不会自动删除远端目标（避免误删已存在的同名文件）；本地 `/tmp` 临时文件始终清理（除非 `--keep-smoke`）。
- 清理只删除本次上传文件，并且仅在目标目录刷新为空时才删除目标目录，绝不递归删除非空目录。

## 4. 300MiB 实测（2026-12-17 16:52–16:54 UTC）

执行命令：

```bash
python3 tools/ol_upload.py --smoke --smoke-size-mb 300 \
    --smoke-remote /Quark/_probe_ol/300mb.bin
```

结果：

| 项目 | 值 |
|---|---:|
| 文件 | `/tmp` 随机文件，**314,572,800 bytes = 300 MiB** |
| 上传目标 | `/Quark/_probe_ol/300mb.bin` |
| 分片 | 30 × 10MiB（`chunk_size=10485760`），`sent_chunks=30`，`skipped_chunks=0` |
| MD5 | `42424ec86369dc0a25a277106f8ed3f8` |
| SHA1 | `7272ec5c270426d294aa4c4d7f8c7dfce1043f82` |
| `/api/fs/get` 校验 | `size=314572800`，`verified=true`，`provider=Quark` |
| 随机文件生成 | 5.221 s |
| 哈希阶段（含登录） | 1.239 s |
| 上传（init → complete） | **97.601 s** |
| 上传吞吐（init → complete） | **3.074 MiB/s**（约 3.22 MB/s） |
| 上传函数总耗时（含登录/哈希/校验） | 100.31 s |
| 远端清理 | 文件删除成功；空目录 `/Quark/_probe_ol` 删除成功 |
| 清理耗时 | 0.739 s |
| 整个 smoke 总耗时 | 106.273 s |

清理确认：

- `/Quark` 刷新列表后不再有 `_probe_ol` / `300mb.bin`；`/api/fs/get /Quark/_probe_ol` 返回 `object not found`。
- 本地临时文件 `/tmp/ol_upload_smoke_*.bin` 已删除。
- OpenList 容器内 `temp/multipart` 为空。

测试时同机有两个 `tools/mp4_archive.py` worker 在运行（使用 `/Quark/hanser直播回放_MP4`，与本测试不同目录），
上述吞吐为共享环境下的实测值。另外一次 4MiB smoke 也通过。

### 首次 300MiB 尝试的并发异常（已处理）

首次 300MiB 尝试在 verify 阶段失败：OpenList 日志显示测试期间出现了非本进程的 `/api/fs/remove` 请求，
目标目录 `/Quark/_probe_ol` 在分片上传期间消失，完成后的文件实际出现在 `/Quark/300mb.bin`。
该文件已通过 `/api/fs/remove` 删除；随后为验证加上“先刷新父目录列表再 `/api/fs/get`”，
并在没有并发清理的情况下重跑，即上表的成功结果。

因此：

- **不要删除正在上传的目标目录**；多人/多任务测试不要共用同一个 `_probe_ol` 目标路径。
- 大文件完成后若 `/api/fs/get` 暂时返回 `object not found`，先对父目录执行 `refresh: true` 的
  `/api/fs/list`，再查 `get`（模块已内置）。
- 测试/生产批次不要用 `--smoke` 目标，生产路径固定为
  `/Quark/hanser直播回放_MP4/YYYY-MM-DD.mp4` 等独立文件。

## 5. 使用注意

- 模块已可被 `tools/mp4_archive.py` 直接 `from ol_upload import upload` 调用；
  返回字段保持 `res.get("ok")` 兼容。
- 不要经公开域名对 1–5GB 使用 `/api/fs/put` 单请求：Nginx 单请求上限 95MB；本模块的 10MiB 分片
  可通过公开入口，但生产批量建议使用本机 `http://127.0.0.1:5244`。
- 断点续传依赖同一会话（默认 30 分钟无活动过期）以及一致的路径/大小/MD5/SHA1；断点重跑时不要改文件，
  也不要用 `--overwrite` 去覆盖另一个已存在的目标。
- 上传前请确保本地文件完整、大小在 6TiB 配额内、目标目录不要被并发删除。
- 模块只做 `/api/fs/get` size 校验（任务要求）；未额外下载 300MiB 回读 MD5。若要强一致校验，
  可对关键文件走 WebDAV 回读并比对本地 MD5/SHA1（参考 `research/QUARK_UPLOAD.md`）。
