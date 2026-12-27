import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import urllib.parse
import urllib.request

HASHTAGS = ["westend", "londontheatre", "musicaltheatre"]
NEGATIVE_KEYWORDS = {"projector", "surround sound", "home theatre", "home theater", "sofa", "soundbar"}
DAYS_BACK = 7
MAX_PER_PLATFORM = 12

NOW = datetime.now(timezone.utc)
CUTOFF = NOW - timedelta(days=DAYS_BACK)


def http_get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "theatre-video-radar/1.0"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_json(url: str, payload: dict, token: str) -> list:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode("utf-8"))


def is_clean_theatre(text: str) -> bool:
    low = (text or "").lower()
    return not any(bad in low for bad in NEGATIVE_KEYWORDS)


def calc_velocity(views: int, published_dt: datetime) -> float:
    age_days = max((NOW - published_dt).total_seconds() / 86400.0, 0.25)
    return round(views / age_days, 1)


def parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def fetch_youtube(api_key: str) -> list[dict]:
    if not api_key:
        print("Skipping YouTube: YOUTUBE_API_KEY not set")
        return []

    query = " OR ".join(f"#{tag}" for tag in HASHTAGS)
    params = urllib.parse.urlencode({
        "part": "snippet",
        "q": query,
        "type": "video",
        "order": "viewCount",
        "publishedAfter": CUTOFF.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "maxResults": 30,
        "key": api_key,
    })
    search_data = http_get_json(f"https://www.googleapis.com/youtube/v3/search?{params}")
    video_ids = [item["id"]["videoId"] for item in search_data.get("items", []) if "videoId" in item.get("id", {})]
    if not video_ids:
        return []

    stats_params = urllib.parse.urlencode({
        "part": "snippet,statistics",
        "id": ",".join(video_ids),
        "key": api_key,
    })
    stats_data = http_get_json(f"https://www.googleapis.com/youtube/v3/videos?{stats_params}")

    results = []
    for item in stats_data.get("items", []):
        snip = item.get("snippet", {})
        stats = item.get("statistics", {})
        title = snip.get("title", "")
        if not is_clean_theatre(f"{title} {snip.get('description', '')}"):
            continue
        pub_dt = parse_iso(snip.get("publishedAt"))
        if not pub_dt or pub_dt < CUTOFF:
            continue
        views = int(stats.get("viewCount", 0))
        results.append({
            "platform": "YouTube",
            "title": title[:140],
            "author": snip.get("channelTitle", ""),
            "url": f"https://www.youtube.com/watch?v={item['id']}",
            "published_at": pub_dt.isoformat(),
            "views": views,
            "likes": int(stats.get("likeCount", 0)),
            "views_per_day": calc_velocity(views, pub_dt),
        })
    return sorted(results, key=lambda x: x["views_per_day"], reverse=True)[:MAX_PER_PLATFORM]


def fetch_tiktok_apify(token: str) -> list[dict]:
    if not token:
        print("Skipping TikTok: APIFY_TOKEN not set")
        return []

    url = "https://api.apify.com/v2/acts/clockworks~tiktok-hashtag-scraper/run-sync-get-dataset-items"
    payload = {
        "hashtags": HASHTAGS,
        "resultsPerPage": 40,
        "shouldDownloadVideos": False,
    }
    items = http_post_json(url, payload, token)
    results = []
    seen = set()
    for item in items:
        vid_url = item.get("webVideoUrl", "")
        if not vid_url or vid_url in seen:
            continue
        text = item.get("text", "")
        if not is_clean_theatre(text):
            continue
        pub_dt = parse_iso(item.get("createTimeISO"))
        if not pub_dt or pub_dt < CUTOFF:
            continue
        seen.add(vid_url)
        views = int(item.get("playCount", 0) or 0)
        results.append({
            "platform": "TikTok",
            "title": (text or "TikTok video")[:140],
            "author": item.get("authorMeta", {}).get("name", ""),
            "url": vid_url,
            "published_at": pub_dt.isoformat(),
            "views": views,
            "likes": int(item.get("diggCount", 0) or 0),
            "views_per_day": calc_velocity(views, pub_dt),
        })
    return sorted(results, key=lambda x: x["views_per_day"], reverse=True)[:MAX_PER_PLATFORM]


def fetch_instagram_apify(token: str) -> list[dict]:
    if not token:
        print("Skipping Instagram: APIFY_TOKEN not set")
        return []

    url = "https://api.apify.com/v2/acts/apify~instagram-hashtag-scraper/run-sync-get-dataset-items"
    payload = {
        "hashtags": HASHTAGS,
        "resultsType": "reels",
        "resultsLimit": 40,
    }
    items = http_post_json(url, payload, token)
    results = []
    seen = set()
    for item in items:
        post_url = item.get("url", "")
        if not post_url or post_url in seen:
            continue
        caption = item.get("caption", "")
        if not is_clean_theatre(caption):
            continue
        pub_dt = parse_iso(item.get("timestamp"))
        if not pub_dt or pub_dt < CUTOFF:
            continue
        seen.add(post_url)
        views = int(item.get("videoViewCount") or item.get("videoPlayCount") or 0)
        likes = int(item.get("likesCount", 0) or 0)
        metric = views if views > 0 else likes * 10
        results.append({
            "platform": "Instagram",
            "title": (caption or "Instagram Reel")[:140],
            "author": item.get("ownerUsername", ""),
            "url": post_url,
            "published_at": pub_dt.isoformat(),
            "views": views,
            "likes": likes,
            "views_per_day": calc_velocity(metric, pub_dt),
        })
    return sorted(results, key=lambda x: x["views_per_day"], reverse=True)[:MAX_PER_PLATFORM]


def main() -> None:
    yt_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    apify_token = os.getenv("APIFY_TOKEN", "").strip()

    all_videos = []
    errors = []

    for label, fn, arg in [
        ("YouTube", fetch_youtube, yt_key),
        ("TikTok", fetch_tiktok_apify, apify_token),
        ("Instagram", fetch_instagram_apify, apify_token),
    ]:
        try:
            all_videos.extend(fn(arg))
        except Exception as exc:
            msg = f"{label}: {exc}"
            print(msg)
            errors.append(msg)

    out_dir = Path("docs")
    out_dir.mkdir(exist_ok=True)
    payload = {
        "updated_at": NOW.isoformat(),
        "window_days": DAYS_BACK,
        "hashtags": HASHTAGS,
        "errors": errors,
        "videos": sorted(all_videos, key=lambda x: x["views_per_day"], reverse=True),
    }
    (out_dir / "data.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {len(all_videos)} videos to docs/data.json")


if __name__ == "__main__":
    main()
