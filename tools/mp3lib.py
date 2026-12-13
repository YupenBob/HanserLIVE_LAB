#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Core helpers for the hanser MP3 archive pipeline.

Everything is stdlib + curl + ffmpeg so the same file runs on all nodes
(local aarch64, amd/twr x86_64) without the YoudaoCloud venv.
"""

from __future__ import annotations

import json
import os
import time
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
YD_COOKIE = Path.home() / ".config" / "ydc" / "cookies.json"
BILI_COOKIE = BASE / "tools" / ".bili_cookies.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
API = "https://hardware-cloud-disk.youdao.com"
COLUMN = "hanser直播回放_MP3"
COLUMN_KEY = os.environ.get("YDC_COLUMN", "C_CBED533B29214C5C87FCBA595670BA1D")
VENV = os.path.expanduser("~/YoudaoCloud/.venv/bin/python")
SEGMENT_SEC = 600


# ---------------------------------------------------------------- cookies ---
def ydc_cookies() -> str:
    data = json.load(open(YD_COOKIE, encoding="utf-8"))
    if "cookies" in data:
        data = data["cookies"]
    return "; ".join(f"{k}={v}" for k, v in data.items())


def bili_cookies() -> str:
    try:
        data = json.load(open(BILI_COOKIE, encoding="utf-8")).get("cookies") or {}
        return "; ".join(f"{k}={v}" for k, v in data.items())
    except Exception:
        return ""


# -------------------------------------------------------------------- http ---
def http_json(url: str, headers: dict | None = None, timeout: int = 20):
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def bili_json(path: str, params: dict):
    url = "https://api.bilibili.com" + path + "?" + urllib.parse.urlencode(params)
    return http_json(url, {
        "Referer": "https://www.bilibili.com/",
        "Cookie": bili_cookies(),
    })


def ydc_json(path: str, form: dict):
    import urllib.parse as up
    data = up.urlencode(form).encode()
    req = urllib.request.Request(API + path, data=data, headers={
        "User-Agent": UA,
        "Cookie": ydc_cookies(),
        "Content-Type": "application/x-www-form-urlencoded",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


# --------------------------------------------------------------- bilibili ---
def bili_view(bvid: str, page: int = 1) -> dict:
    d = bili_json("/x/web-interface/view", {"bvid": bvid})
    if d.get("code") != 0:
        raise RuntimeError(f"view {bvid}: {d.get('code')} {d.get('message')}")
    v = d["data"]
    pages = v.get("pages") or []
    if page < 1 or page > max(len(pages), 1):
        raise RuntimeError(f"{bvid}: page {page} out of range ({len(pages)})")
    pg = pages[page - 1] if pages else {"cid": v["cid"], "duration": v["duration"], "part": v["title"]}
    return {
        "bvid": bvid, "page": page, "cid": pg["cid"],
        "title": v["title"], "part": pg.get("part") or v["title"],
        "duration": pg.get("duration") or v["duration"],
        "author": v["owner"]["name"], "mid": v["owner"]["mid"],
        "pages": len(pages),
    }


def bili_playurl(bvid: str, cid: int) -> dict:
    d = bili_json("/x/player/wbi/playurl", {
        "bvid": bvid, "cid": cid, "qn": 64, "fnval": 4048, "fourk": 1,
    })
    if d.get("code") != 0:
        raise RuntimeError(f"playurl {bvid}: {d.get('code')} {d.get('message')}")
    return d["data"]


def pick_audio(data: dict) -> dict:
    dash = data.get("dash") or {}
    audios = dash.get("audio") or []
    if not audios:
        raise RuntimeError("no dash audio")
    # prefer the highest bitrate AAC track
    return max(audios, key=lambda a: a.get("bandwidth") or 0)


# ---------------------------------------------------------------- download ---
def download(url: str, dest: Path, referer: str = "https://www.bilibili.com/",
             alts: list[str] | None = None, chunk: int = 4 << 20,
             timeout: int = 90, max_retries: int = 6) -> Path:
    """Bilibili CDN rejects open-ended ranges and occasionally stalls.

    Fetch bounded chunks, rotate across mirrors on failure.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    urls = [url] + [u for u in (alts or []) if u]
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.unlink(missing_ok=True)
    hdr = dest.with_suffix(dest.suffix + ".hdr")
    offset, total, fails, idx = 0, None, 0, 0
    with open(tmp, "wb") as fh:
        while total is None or offset < total:
            u = urls[idx % len(urls)]
            end = offset + chunk - 1
            cmd = ["curl", "-sS", "--fail", "--max-time", str(timeout),
                   "-H", f"Referer: {referer}", "-A", UA,
                   "-H", f"Range: bytes={offset}-{end}",
                   "-D", str(hdr), "-o", "-", u]
            r = subprocess.run(cmd, capture_output=True)
            if r.returncode == 0 and r.stdout:
                if total is None:
                    mm = re.search(rb"content-range:\s*bytes\s+\d+-\d+/(\d+)",
                                   hdr.read_bytes(), re.I)
                    total = int(mm.group(1)) if mm else None
                    if total is None:
                        raise RuntimeError("no content-range; cannot determine size")
                fh.write(r.stdout)
                offset += len(r.stdout)
                fails = 0
                continue
            fails += 1
            idx += 1
            if fails > max_retries:
                raise RuntimeError(f"curl failed after {fails} tries: {r.stderr[:160]}")
            time.sleep(1.5 * fails)
    hdr.unlink(missing_ok=True)
    if total is not None and tmp.stat().st_size != total:
        raise RuntimeError(f"size mismatch {tmp.stat().st_size}/{total}")
    tmp.replace(dest)
    return dest


# ------------------------------------------------------------------ ffmpeg ---
def ffprobe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def encode_mp3(sources: list[Path], out: Path, bitrate: int = 96) -> Path:
    """Encode one or more audio files to a single CBR mono MP3."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = []
    for i, src in enumerate(sources):
        t = out.with_suffix(f".part{i}.mp3")
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src),
                            "-vn", "-c:a", "libshine", "-b:a", f"{bitrate}k",
                            "-ac", "1", "-ar", "44100", str(t)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"encode {src}: {r.stderr[-300:]}")
        tmp.append(t)
    if len(tmp) == 1:
        tmp[0].replace(out)
        return out
    lst = out.with_suffix(".concat.txt")
    lst.write_text("".join(f"file '{t}'\n" for t in tmp), encoding="utf-8")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                        "-i", str(lst), "-c", "copy", str(out)],
                       capture_output=True, text=True)
    for t in tmp:
        t.unlink(missing_ok=True)
    lst.unlink(missing_ok=True)
    if r.returncode != 0:
        raise RuntimeError(f"concat: {r.stderr[-300:]}")
    return out


def split_mp3(src: Path, max_bytes: int, outdir: Path) -> list[Path]:
    """Split by duration so every part stays under max_bytes (CBR assumption)."""
    size = src.stat().st_size
    if size <= max_bytes:
        return [src]
    dur = ffprobe_duration(src) or 0
    if dur <= 0:
        raise RuntimeError("cannot split without duration")
    n = int(size // max_bytes) + 1
    seg = max(60, int(dur / n) + 1)
    outdir.mkdir(parents=True, exist_ok=True)
    pattern = str(outdir / (src.stem + ".part%02d.mp3"))
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-c", "copy",
                        "-f", "segment", "-segment_time", str(seg),
                        "-reset_timestamps", "1", pattern],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"split: {r.stderr[-300:]}")
    return sorted(outdir.glob(src.stem + ".part*.mp3"))


# ------------------------------------------------------------------- index ---
def hhmm_to_sec(t: str) -> int:
    m = re.match(r"(\d{1,3}):(\d{2})(?::(\d{2}))?", (t or "").strip())
    if not m:
        return 0
    a, b, c = int(m.group(1)), int(m.group(2)), m.group(3)
    return a * 3600 + b * 60 + int(c) if c is not None else a * 60 + b


def parse_transcript_cues(text: str, max_sec: int = 0) -> list[dict]:
    """Transcript markers are H.MM (e.g. 1.49 = 1h49m)."""
    cues = []
    for m in re.finditer(r"(?m)^\s*(\d{1,3})\.(\d{2})\s*[；;]\s*(.+)$", text or ""):
        sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60
        if max_sec and sec > max_sec + 300:
            continue
        cues.append({"t": sec, "text": m.group(3).strip()[:120]})
    return cues


def build_index(mp3: Path, date: str, title: str, source: str,
                songs: list[dict], transcript: str = "",
                segment_sec: int = SEGMENT_SEC) -> dict:
    dur = ffprobe_duration(mp3)
    size = mp3.stat().st_size
    bps = size / dur if dur > 0 else 12000
    segments = []
    t = 0.0
    i = 0
    while t < dur - 1:
        end = min(t + segment_sec, dur)
        segments.append({
            "i": i, "start": round(t, 2), "end": round(end, 2),
            "byte_start": int(t * bps), "byte_end": min(int(end * bps), size),
        })
        t = end
        i += 1
    cue_songs = [{"t": hhmm_to_sec(s.get("time", "")), "name": s.get("name", ""),
                  "author": s.get("author", "")} for s in songs]
    cue_songs = [c for c in cue_songs if 0 <= c["t"] <= dur + 60]
    return {
        "date": date, "title": title, "source": source,
        "duration": round(dur, 2), "size": size,
        "bitrate": round(size * 8 / dur / 1000) if dur else 0,
        "bytes_per_sec": round(bps, 2),
        "segments": segments, "songs": cue_songs,
        "transcript": parse_transcript_cues(transcript, dur),
    }


def write_m3u8(index: dict, mp3_name: str, out: Path) -> Path:
    lines = ["#EXTM3U", "#EXT-X-VERSION:4",
             f"#EXT-X-TARGETDURATION:{int(max(s['end']-s['start'] for s in index['segments']))+1}",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    for s in index["segments"]:
        lines.append(f"#EXTINF:{round(s['end']-s['start'], 3)},")
        lines.append(f"#EXT-X-BYTERANGE:{s['byte_end']-s['byte_start']}@{s['byte_start']}")
        lines.append(mp3_name)
    lines.append("#EXT-X-ENDLIST")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def write_lrc(index: dict, out: Path) -> Path:
    """LRC carrying song + transcript cues (allowed by Youdao)."""
    def fmt(sec: float) -> str:
        m, s = divmod(int(sec), 60)
        return f"[{m:02d}:{s:02d}]"
    rows = []
    for c in index.get("songs") or []:
        rows.append((c["t"], f"♪ {c['name']} - {c['author']}"))
    for c in index.get("transcript") or []:
        rows.append((c["t"], c["text"]))
    rows.sort()
    body = ["[ti:%s]" % index.get("title", ""), "[ar:hanser]",
            "[by:hanserLIVE archive]", "[length:%02d:%02d]" % divmod(int(index["duration"]), 60)]
    body += [fmt(t) + txt for t, txt in rows]
    out.write_text("\n".join(body) + "\n", encoding="utf-8")
    return out




def embed_index(mp3: Path, index: dict) -> dict:
    """Write the JSON index into an ID3 TXXX frame (Youdao only stores mp3)."""
    payload = json.dumps(index, ensure_ascii=False, separators=(",", ":"))
    tmp = mp3.with_suffix(".tag.mp3")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(mp3), "-c", "copy",
                        "-metadata", f"hanser_index={payload}", str(tmp)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"embed index: {r.stderr[-300:]}")
    tmp.replace(mp3)
    index["audio_offset"] = id3_size(mp3)
    return index


def id3_size(path: Path) -> int:
    with open(path, "rb") as fh:
        head = fh.read(10)
    if len(head) < 10 or head[:3] != b"ID3":
        return 0
    size = (head[6] & 0x7F) << 21 | (head[7] & 0x7F) << 14 | (head[8] & 0x7F) << 7 | (head[9] & 0x7F)
    return size + 10


def read_index(path: Path) -> dict:
    """Parse the TXXX hanser_index frame (used by verify/catalog)."""
    raw = Path(path).read_bytes()
    size = id3_size(path)
    body = raw[:size]
    marker = b"hanser_index"
    pos = body.find(marker)
    if pos < 0:
        return {}
    start = body.find(b"{", pos)
    if start < 0:
        return {}
    depth = 0
    for i in range(start, len(body)):
        c = body[i:i + 1]
        if c == b"{":
            depth += 1
        elif c == b"}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(body[start:i + 1].decode("utf-8", "replace"))
                except Exception:
                    return {}
    return {}


# ------------------------------------------------------------------ youdao ---
def resolve_userid() -> str:
    d = ydc_json("/cloud/user/getUserinfo", {"isCheckSign": "false", "product": "apollo"})
    return d.get("data", {}).get("userId") or d.get("userId") or ""


def column_key(name: str = COLUMN) -> str:
    """Column listing needs the signed API; use the venv SDK on the coordinator."""
    if COLUMN_KEY:
        return COLUMN_KEY
    code = (
        "import json,sys;"
        "from youdaocloud.auth import load_cookies;"
        "from youdaocloud.cloud import HardwareCloud;"
        "c=HardwareCloud(load_cookies());"
        "print(json.dumps([{'t':i.name,'k':i.key} for i in c.children('') if i.kind=='column']))"
    )
    r = subprocess.run([VENV, "-c", code], capture_output=True, text=True)
    for c in json.loads(r.stdout or "[]"):
        if c["t"] == name:
            return c["k"]
    raise RuntimeError(f"column not found: {name}")


def upload_file(path: Path, column: str, ctype: str = "audio/mpeg", timeout: int = 3600) -> dict:
    cmd = ["curl", "-sS", "--max-time", str(timeout), "-b", ydc_cookies(),
           "-F", f"nosFiles=@{path};type={ctype}",
           "-F", f"columnKey={column}",
           "-F", f"userid={resolve_userid()}",
           "-F", "isCheckSign=false", "-F", "product=apollo",
           API + "/cloud/file/batchUpload"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"code": -1, "raw": r.stdout[:200], "err": r.stderr[:200]}


def list_column(column: str, page_size: int = 100) -> list[dict]:
    code = (
        "import json;"
        "from youdaocloud.auth import load_cookies;"
        "from youdaocloud.cloud import HardwareCloud;"
        f"c=HardwareCloud(load_cookies());"
        f"print(json.dumps([{{'title':i.name,'size':i.size,'key':i.key,'url':(i.raw or {{}}).get('audioUrl','')}} "
        f"for i in c.children({column!r}, page_size={page_size}) if i.kind!='column']))"
    )
    r = subprocess.run([VENV, "-c", code], capture_output=True, text=True)
    return json.loads(r.stdout or "[]")


def quota() -> dict:
    d = ydc_json("/cloud/user/getUserinfo", {"isCheckSign": "false", "product": "apollo"})
    return d.get("data") or d
