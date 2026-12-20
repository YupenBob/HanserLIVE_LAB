#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenList 夸克分片上传（仅 Python 标准库）。

公共接口
--------
upload(local_path, remote_path, overwrite=False, log=print) -> dict

流程
----
1. 从 credentials.env 读取 OpenList admin 凭据（环境变量可覆盖），
   登录 POST /api/auth/login，后续请求携带 ``Authorization: <token>``；
2. 一遍读取本地文件，计算 size / MD5 / SHA1 / SHA256；
3. 自动 mkdir 目标父目录（已存在忽略；挂载根目录不重复创建）；
4. POST /api/fs/multipart/init，按 10MiB 分片 PUT /api/fs/multipart/chunk，
   跳过会话里 ``received`` 已覆盖的分片，409/429 与网络错误退避重试；
5. POST /api/fs/multipart/complete（读超时 7200s）；失败时查询
   GET /api/fs/multipart/status?upload_id=...；同一路径/大小/哈希重跑
   可由 init 恢复会话（会话为 OpenList 内存态，默认 30 分钟无活动过期）；
6. 用 POST /api/fs/get 校验远端 size，返回摘要。

CLI
---
    python3 tools/ol_upload.py <local_path> <remote_path> [--overwrite]
    python3 tools/ol_upload.py --smoke [--smoke-size-mb N] [--smoke-remote PATH]

--smoke 会生成 /tmp 下的随机文件，上传、校验、再用 /api/fs/remove 删除
远端文件及（空的）目标目录；默认 16MiB，可用 --smoke-size-mb 300 做
300MiB 冒烟。凭据和 token 不会打印。
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import posixpath
import sys
import tempfile
import time
from urllib.parse import quote, urlencode, urlsplit

DEFAULT_URL = "http://127.0.0.1:5244"
DEFAULT_CREDENTIALS = "/home/ubuntu/CloverCloud/secrets/credentials.env"
CHUNK_SIZE = 10 * 1024 * 1024
HASH_READ_SIZE = 4 * 1024 * 1024
MIB = 1024 * 1024

LOGIN_TIMEOUT = 30
API_TIMEOUT = 60
INIT_TIMEOUT = 120
CHUNK_TIMEOUT = 600
COMPLETE_TIMEOUT = 7200
MAX_CHUNK_ATTEMPTS = 30


class OpenListUploadError(RuntimeError):
    """上传/登录/校验失败。``snapshot`` 是会话 status 响应（如有）。"""

    def __init__(
        self,
        message: str,
        *,
        upload_id: str | None = None,
        http_status: int | None = None,
        snapshot: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.upload_id = upload_id
        self.http_status = http_status
        self.snapshot = snapshot


def _decode_json(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"code": None, "message": raw[:300].decode("utf-8", "replace")}
    if isinstance(obj, dict):
        return obj
    return {"code": None, "message": str(obj)[:300]}


def _brief(obj: dict) -> str:
    """只抽取短小的错误摘要，避免把会话/响应整包写进日志。"""
    if not isinstance(obj, dict):
        return str(obj)[:300]
    bits = []
    if "code" in obj:
        bits.append(f"code={obj.get('code')}")
    msg = obj.get("message")
    if msg:
        bits.append(str(msg)[:300])
    return " ".join(bits) or "unexpected response"


def _read_env_file(path: str) -> dict:
    values: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].lstrip()
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key:
                    values[key] = value
    except (FileNotFoundError, PermissionError, OSError):
        pass
    return values


def _load_settings() -> dict:
    """读取凭据。优先级：环境变量 > credentials.env > 默认值。"""
    cred_path = os.environ.get("OPENLIST_CREDENTIALS_FILE") or DEFAULT_CREDENTIALS
    file_values = _read_env_file(cred_path)

    def pick(*names: str, default: str = "") -> str:
        for name in names:
            value = os.environ.get(name)
            if value:
                return value
        for name in names:
            value = file_values.get(name)
            if value:
                return value
        return default

    username = pick("OPENLIST_ADMIN_USER", "OPENLIST_USER")
    password = pick("OPENLIST_ADMIN_PASSWORD", "OPENLIST_PASSWORD")
    base_url = pick("OPENLIST_URL", default=DEFAULT_URL)
    if not username or not password:
        raise OpenListUploadError(
            "OpenList admin credentials missing; set OPENLIST_ADMIN_USER/"
            "OPENLIST_ADMIN_PASSWORD or populate "
            f"{cred_path} (values are not printed)"
        )
    return {"username": username, "password": password, "url": base_url}


class OpenListClient:
    """极简 OpenList HTTP 客户端（标准库，仅同步调用）。"""

    def __init__(self, base_url: str, username: str, password: str) -> None:
        self.base_url = base_url.rstrip("/")
        parts = urlsplit(self.base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("OPENLIST_URL must be http(s)://host[:port][/prefix]")
        if parts.query or parts.fragment:
            raise ValueError("OPENLIST_URL must not contain query/fragment")
        self.scheme = parts.scheme
        self.host = parts.hostname
        self.port = parts.port
        self.prefix = parts.path.rstrip("/")
        self.username = username
        self.password = password
        self.token: str | None = None

    # ------------------------------------------------------------- transport
    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        body: bytes | None = None,
        headers: dict | None = None,
        timeout: float = API_TIMEOUT,
    ) -> tuple[int, dict, bytes]:
        path = f"{self.prefix}{endpoint}" or "/"
        conn_cls = (
            http.client.HTTPSConnection
            if self.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(self.host, self.port, timeout=timeout)
        try:
            hdrs = dict(headers or {})
            hdrs.setdefault("User-Agent", "ol_upload/1.0")
            hdrs.setdefault("Accept", "application/json")
            hdrs.setdefault("Connection", "close")
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def login(self) -> str:
        body = json.dumps(
            {"username": self.username, "password": self.password},
            ensure_ascii=False,
        ).encode("utf-8")
        status, _, raw = self._request(
            "POST",
            "/api/auth/login",
            body=body,
            headers={"Content-Type": "application/json"},
            timeout=LOGIN_TIMEOUT,
        )
        data = _decode_json(raw)
        if status != 200 or data.get("code") != 200:
            raise OpenListUploadError(
                f"OpenList login failed: HTTP {status}, {_brief(data)}"
            )
        token = (data.get("data") or {}).get("token")
        if not token:
            raise OpenListUploadError("OpenList login failed: no token in response")
        self.token = str(token)
        return self.token

    def api_json(
        self,
        method: str,
        endpoint: str,
        *,
        json_body: dict | None = None,
        body: bytes | None = None,
        headers: dict | None = None,
        timeout: float = API_TIMEOUT,
        auth: bool = True,
        retry_auth: bool = True,
    ) -> tuple[int, dict]:
        hdrs = dict(headers or {})
        if json_body is not None:
            if body is not None:
                raise ValueError("json_body and raw body are mutually exclusive")
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if auth:
            if not self.token:
                self.login()
            hdrs["Authorization"] = self.token
        status, _, raw = self._request(
            method, endpoint, body=body, headers=hdrs, timeout=timeout
        )
        if status == 401 and auth and retry_auth:
            # token 过期：重新登录并重发一次。chunk 的 body 是内存 bytes，可安全重发。
            self.login()
            hdrs["Authorization"] = self.token
            status, _, raw = self._request(
                method, endpoint, body=body, headers=hdrs, timeout=timeout
            )
        return status, _decode_json(raw)

    # --------------------------------------------------------------- methods
    def mkdir(self, path: str) -> tuple[int, dict]:
        return self.api_json("POST", "/api/fs/mkdir", json_body={"path": path})

    def init_multipart(self, headers: dict) -> tuple[int, dict]:
        return self.api_json(
            "POST",
            "/api/fs/multipart/init",
            headers=headers,
            timeout=INIT_TIMEOUT,
        )

    def put_chunk(self, upload_id: str, index: int, data: bytes) -> tuple[int, dict]:
        return self.api_json(
            "PUT",
            "/api/fs/multipart/chunk",
            headers={
                "X-Upload-Id": upload_id,
                "X-Chunk-Index": str(index),
                "Content-Type": "application/octet-stream",
            },
            body=data,
            timeout=CHUNK_TIMEOUT,
        )

    def complete_multipart(self, upload_id: str) -> tuple[int, dict]:
        return self.api_json(
            "POST",
            "/api/fs/multipart/complete",
            headers={"X-Upload-Id": upload_id},
            timeout=COMPLETE_TIMEOUT,
        )

    def multipart_status(self, upload_id: str) -> tuple[int, dict]:
        return self.api_json(
            "GET",
            "/api/fs/multipart/status?" + urlencode({"upload_id": upload_id}),
        )

    def get_file(self, path: str) -> tuple[int, dict]:
        return self.api_json("POST", "/api/fs/get", json_body={"path": path})

    def list_dir(
        self, path: str, *, refresh: bool = False, page: int = 1, per_page: int = 100
    ) -> tuple[int, dict]:
        return self.api_json(
            "POST",
            "/api/fs/list",
            json_body={
                "path": path,
                "page": page,
                "per_page": per_page,
                "refresh": refresh,
            },
        )

    def remove(self, directory: str, names: list[str]) -> tuple[int, dict]:
        return self.api_json(
            "POST",
            "/api/fs/remove",
            json_body={"dir": directory, "names": list(names)},
        )


# ---------------------------------------------------------------- hashing ---
def _hash_file(path: str) -> tuple[int, str, str, str]:
    md5 = hashlib.md5()
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while True:
            block = fh.read(HASH_READ_SIZE)
            if not block:
                break
            md5.update(block)
            sha1.update(block)
            sha256.update(block)
            size += len(block)
    return size, md5.hexdigest(), sha1.hexdigest(), sha256.hexdigest()


# ----------------------------------------------------------------- helpers --
def _normalize_remote(path) -> str:
    p = os.fspath(path)
    if not isinstance(p, str) or not p:
        raise ValueError("remote_path must be a non-empty string")
    if not p.startswith("/"):
        raise ValueError("remote_path must be absolute (start with /)")
    if p.endswith("/"):
        raise ValueError("remote_path must be a file path, not a directory")
    if any(part in (".", "..") for part in p.split("/")):
        raise ValueError("remote_path must not contain '.' or '..' path segments")
    norm = posixpath.normpath(p)
    if norm in ("/", ".") or not posixpath.basename(norm):
        raise ValueError("remote_path must name a file")
    return norm


def _missing_chunks(received, total: int) -> list[int]:
    done: set[int] = set()
    for item in received or []:
        try:
            first, last = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if last < first:
            continue
        done.update(range(max(0, first), min(total - 1, last) + 1))
    return [i for i in range(total) if i not in done]


def _try_status(client: OpenListClient, upload_id: str, log) -> dict | None:
    """失败诊断用：查询会话状态，绝不让诊断本身覆盖原异常。"""
    try:
        status, body = client.multipart_status(upload_id)
    except Exception as exc:  # noqa: BLE001 - 诊断路径必须吞掉所有错误
        log(f"status query failed: {type(exc).__name__}: {exc}")
        return None
    data = body.get("data") if isinstance(body, dict) else None
    data = data if isinstance(data, dict) else {}
    log(
        "session status: "
        f"HTTP {status} code={body.get('code') if isinstance(body, dict) else None} "
        f"state={data.get('state')} "
        f"received_bytes={data.get('received_bytes')} "
        f"storage_progress={data.get('storage_progress')}"
    )
    if data.get("error"):
        log(f"session error: {str(data.get('error'))[:300]}")
    return data or None


def _put_chunk_with_retry(
    client: OpenListClient,
    upload_id: str,
    index: int,
    data: bytes,
    log,
) -> None:
    last_detail = ""
    for attempt in range(1, MAX_CHUNK_ATTEMPTS + 1):
        try:
            status, body = client.put_chunk(upload_id, index, data)
        except (OSError, http.client.HTTPException) as exc:
            last_detail = f"{type(exc).__name__}: {exc}"
        else:
            code = body.get("code")
            if status == 200 and code == 200:
                return
            last_detail = f"HTTP {status}, {_brief(body)}"
            if not (
                status in (401, 409, 429)
                or code in (401, 409, 429)
                or status >= 500
            ):
                raise OpenListUploadError(
                    f"chunk {index} rejected: {last_detail}",
                    upload_id=upload_id,
                    http_status=status,
                )
            if status == 401 or code == 401:
                try:
                    client.login()
                except Exception as exc:
                    last_detail += f"; relogin failed: {exc}"
        if attempt >= MAX_CHUNK_ATTEMPTS:
            raise OpenListUploadError(
                f"chunk {index} failed after {attempt} attempts: {last_detail}",
                upload_id=upload_id,
            )
        wait = min(30.0, float(2 ** min(attempt - 1, 5)))
        log(
            f"chunk {index + 1} retry {attempt}/{MAX_CHUNK_ATTEMPTS - 1} "
            f"in {wait:g}s ({last_detail})"
        )
        time.sleep(wait)
    raise OpenListUploadError(  # pragma: no cover - 循环内已覆盖
        f"chunk {index} failed: {last_detail}", upload_id=upload_id
    )


def _upload_with_client(
    client: OpenListClient,
    local_path,
    remote_path,
    *,
    overwrite: bool,
    log,
) -> dict:
    log = log or (lambda *_a, **_kw: None)
    t_start = time.monotonic()

    remote = _normalize_remote(remote_path)
    local = os.fspath(local_path)
    if not os.path.isfile(local):
        raise FileNotFoundError(f"local file not found: {local}")
    if os.path.getsize(local) <= 0:
        raise ValueError("empty files are not supported by multipart upload")

    # 先登录，避免大文件哈希后才因凭据/服务问题失败。
    client.login()
    log(f"login ok; hashing {local}")

    size, md5, sha1, sha256 = _hash_file(local)
    if size <= 0:
        raise ValueError("empty files are not supported by multipart upload")
    t_hashed = time.monotonic()
    log(
        f"hash done: size={size} md5={md5} sha1={sha1} sha256={sha256} "
        f"in {t_hashed - t_start:.2f}s"
    )

    parent = posixpath.dirname(remote)
    # 顶层挂载目录（/Quark、/local 等）已经存在，不对挂载根调用 mkdir。
    if parent not in ("", "/") and posixpath.dirname(parent) not in ("", "/"):
        try:
            status, body = client.mkdir(parent)
        except (OSError, http.client.HTTPException) as exc:
            raise OpenListUploadError(
                f"mkdir {parent} failed: {type(exc).__name__}: {exc}"
            ) from exc
        if not (status == 200 and body.get("code") == 200):
            message = str(body.get("message", ""))
            if not ("exist" in message.lower() or "已存在" in message):
                raise OpenListUploadError(
                    f"mkdir {parent} failed: HTTP {status}, {_brief(body)}",
                    http_status=status,
                )
            log(f"target directory already exists: {parent}")
        else:
            log(f"target directory ready: {parent}")

    init_headers = {
        "File-Path": quote(remote, safe="/"),
        "X-File-Size": str(size),
        "X-Chunk-Size": str(CHUNK_SIZE),
        "Content-Type": "video/mp4",
        "Last-Modified": str(int(os.path.getmtime(local) * 1000)),
        "Overwrite": "true" if overwrite else "false",
        "X-File-Md5": md5,
        "X-File-Sha1": sha1,
        "X-File-Sha256": sha256,
    }

    t_init_start = time.monotonic()
    try:
        status, body = client.init_multipart(init_headers)
    except (OSError, http.client.HTTPException) as exc:
        raise OpenListUploadError(
            f"multipart init failed: {type(exc).__name__}: {exc}"
        ) from exc
    if not (status == 200 and body.get("code") == 200):
        raise OpenListUploadError(
            f"multipart init failed: HTTP {status}, {_brief(body)}",
            http_status=status,
        )

    data = body.get("data") or {}
    upload_id = str(data.get("upload_id") or "")
    if not upload_id:
        raise OpenListUploadError("multipart init failed: no upload_id in response")
    try:
        chunk_size = int(data.get("chunk_size") or CHUNK_SIZE)
        total = int(data.get("total_chunks") or 0)
    except (TypeError, ValueError) as exc:
        raise OpenListUploadError(
            f"multipart init returned invalid chunk metadata: {_brief(body)}",
            upload_id=upload_id,
        ) from exc
    if chunk_size <= 0 or total <= 0:
        raise OpenListUploadError(
            f"multipart init returned invalid chunk metadata: chunk_size={chunk_size} "
            f"total_chunks={total}",
            upload_id=upload_id,
        )

    state = data.get("state")
    resumed = bool(data.get("resumed"))
    log(
        f"init: upload_id={upload_id} state={state} resumed={resumed} "
        f"chunk_size={chunk_size} total_chunks={total} remote={remote}"
    )
    if state not in ("receiving", "failed_retriable", "completed"):
        raise OpenListUploadError(
            f"multipart session is not usable: state={state}",
            upload_id=upload_id,
        )

    todo = [] if state == "completed" else _missing_chunks(data.get("received"), total)
    skipped = total - len(todo)
    sent = 0
    sent_bytes = 0
    if state == "completed":
        log("session already completed; skipping chunk upload")
    else:
        log(f"chunks: total={total} todo={len(todo)} skip={skipped}")
        t_chunks_start = time.monotonic()
        try:
            with open(local, "rb") as fh:
                for pos, index in enumerate(todo, 1):
                    fh.seek(index * chunk_size)
                    chunk = fh.read(chunk_size)
                    if not chunk:
                        raise OpenListUploadError(
                            f"short read at chunk {index}/{total}; local file changed?",
                            upload_id=upload_id,
                        )
                    _put_chunk_with_retry(client, upload_id, index, chunk, log)
                    sent += 1
                    sent_bytes += len(chunk)
                    every = max(1, len(todo) // 10)
                    if pos == len(todo) or pos % every == 0:
                        log(
                            f"chunk {index + 1}/{total} ok "
                            f"({pos}/{len(todo)} sent, {sent_bytes / MIB:.1f} MiB)"
                        )
        except OpenListUploadError:
            _try_status(client, upload_id, log)
            raise
        except Exception as exc:  # noqa: BLE001 - 诊断后统一包装
            _try_status(client, upload_id, log)
            raise OpenListUploadError(
                f"chunk upload failed: {type(exc).__name__}: {exc}",
                upload_id=upload_id,
            ) from exc
        log(f"chunks sent: {sent}/{len(todo)} ({sent_bytes} bytes)")

    # ------------------------------------------------------------- complete
    complete_data: dict | None = None
    try:
        try:
            status, body = client.complete_multipart(upload_id)
        except (OSError, http.client.HTTPException) as exc:
            log(f"complete request interrupted: {type(exc).__name__}: {exc}")
            _try_status(client, upload_id, log)
            status, body = 0, {}
        if status == 200 and body.get("code") == 200:
            candidate = body.get("data") or {}
            if candidate.get("state") == "completed":
                complete_data = candidate
        if complete_data is None:
            log(f"complete did not confirm: HTTP {status}, {_brief(body)}")
            snap = _try_status(client, upload_id, log)
            if snap and snap.get("state") == "completed":
                complete_data = snap
        if complete_data is None:
            raise OpenListUploadError(
                f"multipart complete failed: HTTP {status}, {_brief(body)}",
                upload_id=upload_id,
                http_status=status or None,
            )
    except OpenListUploadError:
        raise
    except Exception as exc:  # noqa: BLE001
        _try_status(client, upload_id, log)
        raise OpenListUploadError(
            f"multipart complete failed: {type(exc).__name__}: {exc}",
            upload_id=upload_id,
        ) from exc
    t_completed = time.monotonic()
    log(
        "complete: state={} storage_progress={} path={}".format(
            complete_data.get("state"),
            complete_data.get("storage_progress"),
            complete_data.get("path"),
        )
    )

    # --------------------------------------------------------------- verify
    verified = None
    last_verify = ""
    for attempt in range(1, 16):
        # 夸克目录是缓存列表；大文件完成后 /api/fs/get 可能暂时查不到。
        # 先强制刷新父目录缓存，再按任务要求用 /api/fs/get 校验。
        try:
            client.list_dir(parent, refresh=True, page=1, per_page=100)
        except (OSError, http.client.HTTPException):
            pass
        try:
            status, body = client.get_file(remote)
        except (OSError, http.client.HTTPException) as exc:
            last_verify = f"{type(exc).__name__}: {exc}"
        else:
            if status == 200 and body.get("code") == 200:
                item = body.get("data") or {}
                try:
                    remote_size = int(item.get("size"))
                except (TypeError, ValueError):
                    remote_size = None
                if remote_size == size:
                    verified = item
                    break
                last_verify = (
                    f"remote size={remote_size!r}, expected={size} "
                    f"({item.get('name')!r})"
                )
            else:
                last_verify = f"HTTP {status}, {_brief(body)}"
        if attempt < 15:
            time.sleep(min(5.0, 1.0 + attempt * 0.5))
    if verified is None:
        raise OpenListUploadError(
            f"remote verify failed after complete: {last_verify}",
            upload_id=upload_id,
        )
    t_verified = time.monotonic()
    log(
        "verify ok: name={} size={} provider={}".format(
            verified.get("name"), verified.get("size"), verified.get("provider")
        )
    )

    transfer_sec = max(1e-9, t_completed - t_init_start)
    elapsed_sec = t_verified - t_start
    return {
        "ok": True,
        "remote_path": remote,
        "local_path": local,
        "size": size,
        "upload_id": upload_id,
        "chunk_size": chunk_size,
        "total_chunks": total,
        "sent_chunks": sent,
        "skipped_chunks": skipped,
        "resumed": resumed,
        "overwrite": bool(overwrite),
        "md5": md5,
        "sha1": sha1,
        "sha256": sha256,
        "verified": True,
        "remote_size": int(verified.get("size")),
        "provider": verified.get("provider"),
        "transfer_sec": round(transfer_sec, 3),
        "hash_sec": round(t_hashed - t_start, 3),
        "elapsed_sec": round(elapsed_sec, 3),
        "throughput_mib_s": round((size / MIB) / transfer_sec, 3),
    }


def upload(local_path, remote_path, overwrite=False, log=print) -> dict:
    """把本地文件分片上传到 OpenList 的 ``remote_path``。

    参数
    ----
    local_path : str | os.PathLike
        本地普通文件路径。
    remote_path : str
        OpenList 中的绝对路径，例如 ``/Quark/hanser直播回放_MP4/2026-12-17.mp4``。
    overwrite : bool
        默认 False。False 时若远程文件已存在，init 会拒绝（file exists）；
        True 时借用 OpenList 的替换逻辑覆盖。
    log : callable
        日志回调，默认 print；不会收到密码/token。

    返回
    ----
    dict: ``ok=True``、``remote_path``、``size``、``upload_id`` 及哈希/耗时/
          吞吐等摘要。失败抛 ``OpenListUploadError``；调用方可用异常上的
          ``upload_id`` 查询 ``/api/fs/multipart/status``，30 分钟内用同样
          的路径/大小/哈希重跑可通过 init 恢复。
    """
    settings = _load_settings()
    client = OpenListClient(settings["url"], settings["username"], settings["password"])
    return _upload_with_client(
        client, local_path, remote_path, overwrite=overwrite, log=log
    )


# ---------------------------------------------------------------- smoke -----
def _generate_random_file(path: str, size: int) -> None:
    remaining = size
    with open(path, "wb") as fh:
        while remaining > 0:
            n = min(MIB, remaining)
            fh.write(os.urandom(n))
            remaining -= n


def _remove_smoke_target(client: OpenListClient, remote_path: str, log) -> dict:
    """删除 smoke 文件；若目标目录为空则删除目标目录并复查。"""
    parent = posixpath.dirname(remote_path)
    name = posixpath.basename(remote_path)
    result = {
        "remote_file_removed": False,
        "remote_dir_removed": False,
        "remote_dir_empty_before_remove": False,
        "remote_dir_exists_after": None,
    }

    try:
        status, body = client.remove(parent, [name])
        if status == 200 and body.get("code") == 200:
            result["remote_file_removed"] = True
            log(f"cleanup: removed remote file {remote_path}")
        else:
            log(f"cleanup: file remove failed: HTTP {status}, {_brief(body)}")
    except (OSError, http.client.HTTPException) as exc:
        log(f"cleanup: file remove error: {type(exc).__name__}: {exc}")

    # 等远端列表刷新；只删除确认空的目录，绝不递归删用户目录。
    empty = False
    for attempt in range(1, 11):
        try:
            status, body = client.list_dir(parent, refresh=True, page=1, per_page=100)
        except (OSError, http.client.HTTPException) as exc:
            log(f"cleanup: list {parent} error: {type(exc).__name__}: {exc}")
            time.sleep(1.0)
            continue
        if status == 200 and body.get("code") == 200:
            content = (body.get("data") or {}).get("content") or []
            if not content:
                empty = True
                break
            if attempt == 1:
                log(
                    f"cleanup: {parent} not empty "
                    f"({len(content)} entries); not removing directory"
                )
            time.sleep(1.0)
        else:
            msg = _brief(body)
            if "not found" in msg.lower() or "no such" in msg.lower():
                # 目录已经不在了
                result["remote_dir_exists_after"] = False
                return result
            log(f"cleanup: list {parent} failed: HTTP {status}, {msg}")
            time.sleep(1.0)
    result["remote_dir_empty_before_remove"] = empty

    if empty:
        grand = posixpath.dirname(parent)
        base = posixpath.basename(parent)
        if base and grand not in ("", "/", parent):
            try:
                status, body = client.remove(grand, [base])
            except (OSError, http.client.HTTPException) as exc:
                log(f"cleanup: dir remove error: {type(exc).__name__}: {exc}")
            else:
                if status == 200 and body.get("code") == 200:
                    result["remote_dir_removed"] = True
                    log(f"cleanup: removed empty remote directory {parent}")
                else:
                    log(
                        f"cleanup: dir remove failed: HTTP {status}, {_brief(body)}"
                    )

    # 复查目录是否仍存在。
    try:
        status, body = client.get_file(parent)
        if status == 200 and body.get("code") == 200:
            result["remote_dir_exists_after"] = True
        else:
            result["remote_dir_exists_after"] = False
    except (OSError, http.client.HTTPException):
        result["remote_dir_exists_after"] = None
    return result


def _smoke(
    *,
    size_mb: int,
    remote_override: str | None,
    overwrite: bool,
    keep_smoke: bool,
    log,
) -> dict:
    if size_mb <= 0:
        raise ValueError("--smoke-size-mb must be positive")
    size = size_mb * MIB
    settings = _load_settings()
    client = OpenListClient(settings["url"], settings["username"], settings["password"])
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    remote = remote_override or f"/Quark/_probe_ol/smoke_{size_mb}mb_{stamp}.bin"
    remote = _normalize_remote(remote)

    fd, local = tempfile.mkstemp(prefix="ol_upload_smoke_", suffix=".bin", dir="/tmp")
    os.close(fd)
    t_gen_start = time.monotonic()
    try:
        _generate_random_file(local, size)
        gen_sec = time.monotonic() - t_gen_start
        log(f"generated {size} random bytes in {local} ({gen_sec:.2f}s)")
        result = _upload_with_client(
            client, local, remote, overwrite=overwrite, log=log
        )
        t_cleanup = time.monotonic()
        cleanup = _remove_smoke_target(client, remote, log)
        cleanup.update(
            {
                "remote_dir_exists_before": True,
                "local_file_kept": bool(keep_smoke),
                "cleanup_sec": round(time.monotonic() - t_cleanup, 3),
            }
        )
        ok = bool(result.get("ok")) and cleanup["remote_file_removed"]
        # 目录必须已被删除或不再存在，才算目标目录清干净。
        if cleanup["remote_dir_exists_after"] is not False:
            ok = False
        return {
            "ok": ok,
            "local_path": local,
            "remote_path": remote,
            "size": size,
            "file_generation_sec": round(gen_sec, 3),
            "upload": result,
            "cleanup": cleanup,
            "total_elapsed_sec": round(time.monotonic() - t_gen_start, 3),
        }
    finally:
        if not keep_smoke:
            try:
                os.unlink(local)
            except FileNotFoundError:
                pass


def _stderr_log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="OpenList Quark multipart uploader (stdlib only)"
    )
    parser.add_argument("local", nargs="?", help="local file to upload")
    parser.add_argument("remote", nargs="?", help="OpenList absolute target path")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="allow replacing an existing remote file (default: refuse)",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="self-test: generate random /tmp file, upload, verify, delete remotely",
    )
    parser.add_argument(
        "--smoke-size-mb",
        type=int,
        default=16,
        help="random file size for --smoke in MiB (default: 16)",
    )
    parser.add_argument(
        "--smoke-remote",
        default=None,
        help="remote path for --smoke (default: /Quark/_probe_ol/smoke_<n>mb_<utc>.bin)",
    )
    parser.add_argument(
        "--keep-smoke",
        action="store_true",
        help="keep generated local smoke file (remote is still cleaned)",
    )
    args = parser.parse_args(argv)

    if args.smoke:
        if args.local or args.remote:
            parser.error("--smoke does not take positional local/remote arguments")
        try:
            summary = _smoke(
                size_mb=args.smoke_size_mb,
                remote_override=args.smoke_remote,
                overwrite=args.overwrite,
                keep_smoke=args.keep_smoke,
                log=_stderr_log,
            )
        except Exception as exc:  # noqa: BLE001 - CLI 边界
            extra = ""
            upload_id = getattr(exc, "upload_id", None)
            if upload_id:
                extra = f" (upload_id={upload_id}; rerun to resume if still in 30min TTL)"
            print(f"smoke failed: {type(exc).__name__}: {exc}{extra}", file=sys.stderr)
            return 1
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary.get("ok") else 1

    if not args.local or not args.remote:
        parser.error("provide <local_path> <remote_path>, or use --smoke")
    try:
        result = upload(
            args.local, args.remote, overwrite=args.overwrite, log=_stderr_log
        )
    except Exception as exc:  # noqa: BLE001 - CLI 边界
        extra = ""
        upload_id = getattr(exc, "upload_id", None)
        if upload_id:
            extra = f" (upload_id={upload_id}; rerun to resume if still in 30min TTL)"
        print(f"upload failed: {type(exc).__name__}: {exc}{extra}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
