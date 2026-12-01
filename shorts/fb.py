"""Post a finished video to a Facebook Page (Graph API, resumable upload).

    python -m shorts.fb outputs/<workdir>/final.mp4

Reads the caption from the sibling script.json (shorts) or story.json (long)
and uploads the file to the Page given by the FB_PAGE_ID / FB_PAGE_TOKEN
environment variables (set as repository Secrets).

Resumable protocol (start -> transfer -> finish) handles any size, from a
60-second Short to a 15-minute story. PUBLIC visibility, always.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import requests

API = "https://graph.facebook.com/v23.0"
CHUNK = 8 * 1024 * 1024          # 8 MB per transfer request
MAX_TRIES = 3
SLEEP_S = 3


def _load_caption(video: Path) -> tuple[str, str]:
    """Title + description from the JSON sitting next to final.mp4."""
    for name in ("script.json", "story.json"):
        meta = video.parent / name
        if meta.exists():
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                title = str(data.get("title", "")).strip() or video.parent.name
                desc = str(data.get("description", "")).strip()
                return title, desc
            except Exception:               # noqa: BLE001 — caption is best-effort
                break
    return video.parent.name, ""


def _graph(url: str, params: dict) -> dict:
    last = "unknown error"
    for attempt in range(1, MAX_TRIES + 1):
        try:
            r = requests.get(url, params=params, timeout=60)
            data = r.json()
            if r.status_code == 200 and "error" not in data:
                return data
            last = f"HTTP {r.status_code}: {json.dumps(data)[:200]}"
        except Exception as exc:            # noqa: BLE001 — network hiccups retry
            last = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(f"  [warn] GET attempt {attempt}/{MAX_TRIES} failed — {last}")
        time.sleep(SLEEP_S)
    raise SystemExit(f"[✗] Facebook GET failed {MAX_TRIES} times: {last}")


def _post(url: str, params: dict, data: bytes | None = None, files=None) -> dict:
    last = "unknown error"
    for attempt in range(1, MAX_TRIES + 1):
        try:
            r = requests.post(url, params=params, data=data, files=files, timeout=600)
            payload = r.json()
            if r.status_code in (200, 201) and "error" not in payload:
                return payload
            last = f"HTTP {r.status_code}: {json.dumps(payload)[:200]}"
        except Exception as exc:            # noqa: BLE001
            last = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(f"  [warn] POST attempt {attempt}/{MAX_TRIES} failed — {last}")
        time.sleep(SLEEP_S)
    raise SystemExit(f"[✗] Facebook POST failed {MAX_TRIES} times: {last}")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        raise SystemExit("usage: python -m shorts.fb <path/to/final.mp4>")
    video = Path(args[0]).resolve()
    if not video.exists():
        raise SystemExit(f"[✗] video not found: {video}")

    page_id = os.environ.get("FB_PAGE_ID", "").strip()
    token = os.environ.get("FB_PAGE_TOKEN", "").strip()
    if not page_id or not token:
        print("  [fb] FB_PAGE_ID / FB_PAGE_TOKEN not set — skipping Facebook.")
        return 0

    title, desc = _load_caption(video)
    videos_url = f"{API}/{page_id}/videos"
    base = {"access_token": token}
    size = video.stat().st_size
    print(f"  [fb] uploading {video.name} ({size / 1048576:.1f} MB) to page {page_id}")

    # 1) start --------------------------------------------------------------
    started = _post(videos_url, {
        **base, "upload_phase": "start", "file_size": str(size),
    })
    session_id = started["upload_session_id"]
    video_id = started["video_id"]
    print(f"  [fb] session {session_id} (video {video_id})")

    # 2) transfer, chunk after chunk ----------------------------------------
    offset = int(started.get("start_offset", 0))
    with video.open("rb") as fh:
        while True:
            fh.seek(offset)
            chunk = fh.read(CHUNK)
            if not chunk:
                break
            res = _post(videos_url, {
                **base, "upload_session_id": session_id,
                "start_offset": str(offset), "upload_phase": "transfer",
            }, data=chunk)
            offset = int(res.get("end_offset", offset + len(chunk)))
            done = min(offset, size) / size
            print(f"  [fb]   {done * 100:5.1f}%  (offset {offset})")

    # 3) finish -------------------------------------------------------------
    _post(videos_url, {
        **base, 
