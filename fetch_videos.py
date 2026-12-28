import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
import urllib.parse
import urllib.request

# London-theatre only. #musicaltheatre on its own is not enough: a video has to
# mention the West End, London theatre or a London venue in its title,
# description or channel.
HASHTAGS = ["westend", "londontheatre", "westendtheatre", "westendlive"]

YOUTUBE_QUERIES = [
    "west end theatre",
    "west end musical",
    "west end show",
    "#westend",
    "#londontheatre",
    "London theatre",
]

NEGATIVE_KEYWORDS = {"projector", "surround sound", "home theatre", "home theater", "sofa", "soundbar"}

# A London mention on its own is not enough: "West End" also names districts in
# Cologne and Vancouver and a Pet Shop Boys song, and "London" turns up in
# videos about narrowboats and gasholders. So a video needs a London signal
# plus a theatre word, or a London venue name.
LONDON_ANCHORS = [
    "west end",
    "westend",
    "london",
    "theatreland",
    "off-west end",
    "off west end",
]

THEATRE_ANCHORS = (
    r"theat(?:re|er)|musical|west end show|westend show|curtain call|matinee"
    r"|pantomime|\bpanto\b|stage show|playhouse"
)

# Venues whose names are distinctive enough to stand on their own.
LONDON_VENUES = [
    "adelphi theatre",
    "aldwych theatre",
    "ambassadors theatre",
    "apollo victoria",
    "arcola theatre",
    "arts theatre",
    "barbican",
    "bridge theatre",
    "bush theatre",
    "cadogan hall",
    "charing cross theatre",
    "criterion theatre",
    "dominion theatre",
    "donmar warehouse",
    "duchess theatre",
    "duke of york's theatre",
    "fortune theatre",
    "garrick theatre",
    "gielgud theatre",
    "gillian lynne theatre",
    "harold pinter theatre",
    "hampstead theatre",
    "his majesty's theatre",
    "jermyn street theatre",
    "kiln theatre",
    "london coliseum",
    "lyceum theatre",
    "menier chocolate factory",
    "national theatre",
    "noel coward theatre",
    "noël coward theatre",
    "novello theatre",
    "old vic",
    "open air theatre",
    "orange tree theatre",
    "prince edward theatre",
    "prince of wales theatre",
    "regent's park theatre",
    "royal court theatre",
    "royal opera house",
    "sadler's wells",
    "savoy theatre",
    "shaftesbury theatre",
    "shakespeare's globe",
    "soho theatre",
    "southbank centre",
    "st martin's theatre",
    "the other palace",
    "trafalgar theatre",
    "vaudeville theatre",
    "victoria palace theatre",
    "wyndham's theatre",
    "young vic",
]

DAYS_BACK = 7
MAX_PER_PLATFORM = 12
SEARCH_RESULTS_PER_QUERY = 25
# Apify is billed per result on the free $5/month credit and a month can hold
# five Mondays, so the paid pulls stay small. YouTube is free, so it is not
# trimmed. The page shows at most MAX_PER_PLATFORM per platform either way.
APIFY_RESULTS_PER_SOURCE = 15

NOW = datetime.now(timezone.utc)
CUTOFF = NOW - timedelta(days=DAYS_BACK)

QUERY_ERRORS: list[str] = []

def _term_re(terms: list[str]) -> re.Pattern:
    return re.compile(
        r"(?<![a-z0-9])(?:"
        + "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))
        + r")(?![a-z0-9])",
        re.IGNORECASE,
    )


_VENUE_RE = _term_re(LONDON_VENUES)
_LONDON_RE = _term_re(LONDON_ANCHORS)
_THEATRE_RE = re.compile(THEATRE_ANCHORS, re.IGNORECASE)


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


def is_london_theatre(*texts: str) -> bool:
    """True when the text is about London theatre and not home-cinema kit."""
    blob = " ".join(text for text in texts if text).lower()
    if any(bad in blob for bad in NEGATIVE_KEYWORDS):
        return False
    if _VENUE_RE.search(blob):
        return True
    return bool(_LONDON_RE.search(blob) and _THEATRE_RE.search(blob))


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

    video_ids: list[str] = []
    for query in YOUTUBE_QUERIES:
        params = urllib.parse.urlencode({
            "part": "snippet",
            "q": query,
            "type": "video",
            "order": "viewCount",
            "publishedAfter": CUTOFF.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "maxResults": SEARCH_RESULTS_PER_QUERY,
            "key": api_key,
        })
        try:
            search_data = http_get_json(f"https://www.googleapis.com/youtube/v3/search?{params}")
        except Exception as exc:
            msg = f"YouTube search '{query}': {exc}"
            print(msg)
            QUERY_ERRORS.append(msg)
            continue
        for item in search_data.get("items", []):
            vid = item.get("id", {}).get("videoId")
            if vid and vid not in video_ids:
                video_ids.append(vid)
    if not video_ids:
        return []

    results = []
    for start in range(0, len(video_ids), 50):
        chunk = video_ids[start:start + 50]
        stats_params = urllib.parse.urlencode({
            "part": "snippet,statistics",
            "id": ",".join(chunk),
            "key": api_key,
        })
        stats_data = http_get_json(f"https://www.googleapis.com/youtube/v3/videos?{stats_params}")
        for item in stats_data.get("items", []):
            snip = item.get("snippet", {})
            stats = item.get("statistics", {})
            title = snip.get("title", "")
            if not is_london_theatre(title, snip.get("description", ""), snip.get("channelTitle", "")):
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
        "resultsPerPage": APIFY_RESULTS_PER_SOURCE,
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
        author = item.get("authorMeta", {}).get("name", "")
        if not is_london_theatre(text, author):
            continue
        pub_dt = parse_iso(item.get("createTimeISO"))
        if not pub_dt or pub_dt < CUTOFF:
            continue
        seen.add(vid_url)
        views = int(item.get("playCount", 0) or 0)
        results.append({
            "platform": "TikTok",
            "title": (text or "TikTok video")[:140],
            "author": author,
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
        "resultsLimit": APIFY_RESULTS_PER_SOURCE,
    }
    items = http_post_json(url, payload, token)
    results = []
    seen = set()
    for item in items:
        post_url = item.get("url", "")
        if not post_url or post_url in seen:
            continue
        caption = item.get("caption", "")
        author = item.get("ownerUsername", "")
        if not is_london_theatre(caption, author):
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
            "author": author,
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

    errors.extend(QUERY_ERRORS)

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
