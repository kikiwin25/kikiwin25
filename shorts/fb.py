"""Post a finished video to a Facebook Page (Graph API, resumable upload).

    python -m shorts.fb outputs/<workdir>/final.mp4

Caption comes from the sibling script.json (shorts) or story.json (long).
FB_PAGE_ID / FB_PAGE_TOKEN are repository Secrets (token = system user).
The system-user token is exchanged for a PAGE token at runtime: publishing
videos requires the Page token. PUBLIC visibility, always.
"""
from __future__ import annotations

import json, os, sys, time
from pathlib import Path

import requests

API = "https://graph.facebook.com/v23.0"
CHUNK = 8 * 1024 * 1024   # 8 MB per transfer request
TRIES = 3
WAIT = 3


def _caption(video: Path) -> tuple[str, str]:
    for name in ("script.json", "story.json"):
        meta = video.parent / name
        if meta.exists():
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                return (str(data.get("title", "")).strip() or video.parent.name,
                        str(data.get("description", "")).strip())
            except Exception:
                break
    return video.parent.name, ""


def _graph(url: str, params: dict) -> dict:
    last = "unknown error"
    for attempt in range(1, TRIES + 1):
        try:
            r = requests.get(url, params=params, timeout=60)
            data = r.json()
            if r.status_code == 200 and "error" not in data:
                return data
            last = f"HTTP {r.status_code}: {json.dumps(data)[:200]}"
        except Exception as exc:
            last = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(f"  [warn] GET {attempt}/{TRIES} failed - {last}")
        time.sleep(WAIT)
    raise SystemExit(f"[x] Facebook GET failed: {last}")


def _post(url: str, params: dict, data: bytes | None = None) -> dict:
    last = "unknown error"
    for attempt in range(1, TRIES + 1):
        try:
            r = requests.post(url, params=params, data=data, timeout=600)
            payload = r.json()
            if r.status_code in (200, 201) and "error" not in payload:
                return payload
            last = f"HTTP {r.status_code}: {json.dumps(payload)[:200]}"
        except Exception as exc:
            last = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(f"  [warn] POST {attempt}/{TRIES} failed - {last}")
        time.sleep(WAIT)
    raise SystemExit(f"[x] Facebook POST failed: {last}")


def main() -> int:
    args = sys.argv[1:]
    if not args:
        raise SystemExit("usage: python -m shorts.fb <path/to/final.mp4>")
    video = Path(args[0]).resolve()
    if not video.exists():
        raise SystemExit(f"[x] video not found: {video}")

    page_id = os.environ.get("FB_PAGE_ID", "").strip()
    token = os.environ.get("FB_PAGE_TOKEN", "").strip()
    if not page_id or not token:
        print("  [fb] FB_PAGE_ID / FB_PAGE_TOKEN not set - skipping Facebook.")
        return 0

    # 0) diagnostics: which permissions are granted on this token
    perms = _graph(f"{API}/me/permissions", {"access_token": token}).get("data", [])
    ok = {p["permission"] for p in perms if p.get("status") == "granted"}
    print(f"  [fb] perms granted: {sorted(ok & {'pages_show_list', 'pages_read_engagement', 'pages_manage_posts'})}")

    # 1) exchange the system-user token for a PAGE token (videos require it)
    info = _graph(f"{API}/{page_id}", {"access_token": token, "fields": "name,access_token"})
    page_token = info.get("access_token") or token
    print(f"  [fb] page token ready for '{info.get('name', page_id)}'")

    base = {"access_token": page_token}
    url = f"{API}/{page_id}/videos"
    size = video.stat().st_size
    title, desc = _caption(video)
    print(f"  [fb] uploading {video.name} ({size / 1048576:.1f} MB) to page {page_id}")

    # 2) start
    started = _post(url, {**base, "upload_phase": "start", "file_size": str(size)})
    session_id = started["upload_session_id"]
    video_id = started["video_id"]
    print(f"  [fb] session {session_id} (video {video_id})")

    # 3) transfer chunk by chunk
    offset = int(started.get("start_offset", 0))
    with video.open("rb") as fh:
        while True:
            fh.seek(offset)
            chunk = fh.read(CHUNK)
            if not chunk:
                break
            res = _post(url, {**base, "upload_session_id": session_id,
                              "start_offset": str(offset),
                              "upload_phase": "transfer"}, data=chunk)
            offset = int(res.get("end_offset", offset + len(chunk)))
            print(f"  [fb]   {min(offset, size) / size * 100:5.1f}%")

    # 4) finish
    _post(url, {**base, "upload_session_id": session_id, "upload_phase": "finish",
                "title": title[:250],
                "description": (title + "\n\n" + desc)[:4900]})
    print("  [fb] transfer finished - waiting for Facebook processing ...")

    # 5) poll status
    st: dict = {}
    for _ in range(20):
        time.sleep(6)
        st = _graph(f"{API}/{video_id}", {**base, "fields": "status,permalink_url"})
        progress = str(st.get("status", {}).get("video_status", ""))
        print(f"  [fb]   status: {progress}")
        if progress in ("published", "ready", "processing_completed"):
            break
        if progress in ("error", "not_authorized", "processing_error"):
            raise SystemExit(f"[x] Facebook rejected the video: {progress}")

    link = st.get("permalink_url") or ""
    print(f"  OK Facebook: https://www.facebook.com/{page_id}/videos/{video_id} {link}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nAborted.")
        raise SystemExit(130)
