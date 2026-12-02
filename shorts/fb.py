"""Post a finished video to a Facebook Page (Graph API).

    python -m shorts.fb outputs/<workdir>/final.mp4

Caption comes from the sibling script.json (shorts) or story.json (long).
FB_PAGE_ID / FB_PAGE_TOKEN are repository Secrets (token = system user).
Flow per the current Meta docs ("Publish with the Video API"):
  1. exchange the system-user token for a PAGE token
  2. start an upload session:  POST /{app-id}/uploads
  3. stream the complete file to /upload:<SESSION_ID>
  4. publish it on the Page with the handle (graph-video host)
PUBLIC visibility, always.
"""
from __future__ import annotations

import json, os, sys, time
from pathlib import Path

import requests

API = "https://graph.facebook.com/v23.0"
VIDEO_API = "https://graph-video.facebook.com/v23.0"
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


def _post_form(url: str, data: dict) -> dict:
    last = "unknown error"
    for attempt in range(1, TRIES + 1):
        try:
            r = requests.post(url, data=data, timeout=600)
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
    app_id = os.environ.get("FB_APP_ID", "").strip() or "29637948309175371"
    if not page_id or not token:
        print("  [fb] FB_PAGE_ID / FB_PAGE_TOKEN not set - skipping Facebook.")
        return 0

    # 1) PAGE token (videos require it) — also validates the page id
    info = _graph(f"{API}/{page_id}", {"access_token": token, "fields": "name,access_token"})
    page_token = info.get("access_token") or token
    print(f"  [fb] page token ready for '{info.get('name', page_id)}'")

    size = video.stat().st_size
    title, desc = _caption(video)
    print(f"  [fb] uploading {video.name} ({size / 1048576:.1f} MB) via resumable API")

    # 2) start an upload session (Resumable Upload API - POST per docs)
    started = _post_form(f"{API}/{app_id}/uploads", {
        "access_token": token, "file_name": video.name,
        "file_length": str(size), "file_type": "video/mp4"})
    session = started["id"]          # "upload:<SESSION_ID>"
    # The initial request must match the file_length declared above. Passing
    # the open file streams it without loading the whole video into memory.
    with video.open("rb") as fh:
        response = requests.post(f"{API}/{session}",
                                 headers={"Authorization": f"OAuth {token}", "file_offset": "0"},
                                 data=fh, timeout=600)
    payload = response.json()
    handle = payload.get("h")
    if not response.ok or not handle:
        raise SystemExit(f"[x] Facebook file transfer failed (HTTP {response.status_code}): "
                         f"{json.dumps(payload.get('error') or payload.get('debug_info') or 'no file handle')[:200]}")
    print("  [fb] file handle ready - publishing on the Page ...")

    # 4) publish on the Page with the handle (graph-video host, plain as fallback)
    pub = {"access_token": page_token,
           "title": title[:250],
           "description": (title + "\n\n" + desc)[:4900],
           "fbuploader_video_file_chunk": handle}
    try:
        published = _post_form(f"{VIDEO_API}/{page_id}/videos", pub)
    except SystemExit:
        print("  [fb] graph-video host refused - retrying on graph.facebook.com")
        published = _post_form(f"{API}/{page_id}/videos", pub)
    video_id = published["id"]
    print("  [fb] published - waiting for Facebook processing ...")

    # 5) poll status
    st: dict = {}
    for _ in range(20):
        time.sleep(6)
        st = _graph(f"{API}/{video_id}", {"access_token": page_token,
                                          "fields": "status,permalink_url"})
        progress = str(st.get("status", {}).get("video_status", ""))
        print(f"  [fb]   status: {progress}")
        if progress in ("published", "ready", "processing_completed"):
            break
        if progress in ("error", "not_authorized", "processing_error"):
            raise SystemExit(f"[x] Facebook rejected the video: {progress}")

    else:
        raise SystemExit(f"Facebook accepted video {video_id}, but processing is not confirmed; do not retry blindly.")

    link = st.get("permalink_url") or ""
    print(f"  OK Facebook: https://www.facebook.com/{page_id}/videos/{video_id} {link}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as out:
            print(f"Facebook video: https://www.facebook.com/{page_id}/videos/{video_id}", file=out)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nAborted.")
        raise SystemExit(130)
