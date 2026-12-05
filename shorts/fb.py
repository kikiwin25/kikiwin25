"""Post a finished video to a Facebook Page (Graph API).

    python -m shorts.fb outputs/<workdir>/final.mp4

Caption comes from the sibling script.json (shorts) or story.json (long).
FB_PAGE_ID / FB_PAGE_TOKEN are repository Secrets (token = system user).
Upload the MP4 as multipart source directly to the Page video endpoint.
"""
from __future__ import annotations

import json, os, sys, time
from datetime import datetime
from pathlib import Path

import requests
from requests_toolbelt.multipart.encoder import MultipartEncoder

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

    # 1) PAGE token (videos require it) — also validates the page id
    info = _graph(f"{API}/{page_id}", {"access_token": token, "fields": "name,access_token"})
    page_token = info.get("access_token") or token
    print(f"  [fb] page token ready for '{info.get('name', page_id)}'")

    size = video.stat().st_size
    title, desc = _caption(video)
    print(f"  [fb] uploading {video.name} ({size / 1048576:.1f} MB) directly to Page")
    publication = {"published": "true"}
    if os.environ.get("PUBLICATION_SLOTS"):
        stamp = video.with_suffix(".publish-at").read_text().strip()
        target = int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())
        if target < time.time() + 600:
            raise SystemExit("Facebook slot too close or expired; not posting publicly")
        publication = {"published": "false", "scheduled_publish_time": str(target)}
    with video.open("rb") as fh:
        body = MultipartEncoder(fields={"source": (video.name, fh, "video/mp4"),
                                        "title": title[:250], **publication,
                                        "description": (title + "\n\n" + desc)[:4900]})
        response = requests.post(f"{VIDEO_API}/{page_id}/videos", data=body,
                                 headers={"Authorization": f"Bearer {page_token}",
                                          "Content-Type": body.content_type}, timeout=600)
    published = response.json()
    if not response.ok or not published.get("id"):
        error = published.get("error", {})
        raise SystemExit(f"::error::Facebook publish failed: HTTP {response.status_code}, "
                         f"code {error.get('code')}: {error.get('message', 'missing video ID')}")
    video_id = published["id"]
    print(f"::notice::Facebook accepted video https://www.facebook.com/{page_id}/videos/{video_id}")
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
