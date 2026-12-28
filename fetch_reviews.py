"""Weekly pull of London theatre reviews from Instagram and TikTok.

Kept separate from fetch_videos.py so that a reviews failure cannot break the
videos view: each script writes its own JSON file and reports its own errors.
The London/theatre test and the Apify helpers are shared with fetch_videos.py.

What counts as a review here: a post published in the last 7 days that is
about London theatre AND carries review language (review, rating, verdict,
stars, "worth seeing", ...). A cast announcement, ticket promo or generic
stagey clip is dropped.
"""
import json
import os
import re
from pathlib import Path

from fetch_videos import (
    CUTOFF,
    DAYS_BACK,
    NOW,
    calc_velocity,
    is_london_theatre,
    parse_iso,
)
import urllib.request

# Hashtags theatre reviewers actually use, plus the two big London theatre
# tags, because plenty of reviews carry only #westend / #londontheatre.
REVIEW_HASHTAGS = [
    "theatrereview",
    "theatrereviews",
    "westendreviews",
    "londontheatrereviews",
    "londontheatre",
    "westend",
]

# Critics, blogs and review outlets. A handle that does not exist or posts
# nothing in the window simply returns nothing; the run reports which did.
INSTAGRAM_ACCOUNTS = [
    "westendmusicalsuk",
    "westendwilma",
    "londontheatre1",
    "whatsonstage",
    "broadwayworlduk",
    "mytheatremates",
]

TIKTOK_ACCOUNTS = [
    "thesetheatrethoughts",
    "flower.theatre",
    "whatsonstage",
    "westendwilma",
    "officiallondontheatre",
]

HASHTAG_RESULTS = 10   # per hashtag
PROFILE_RESULTS = 8    # per account
MAX_PER_PLATFORM = 24

# "review", "rating", "verdict", star marks: an explicit review.
STRONG_REVIEW_RE = re.compile(
    r"(?<![a-z0-9])(?:reviews?|reviewed|reviewing|rating|rated|verdict|critique)(?![a-z0-9])"
    r"|⭐|★|\b[1-5]\s*/\s*5\b|out of (?:5|five)",
    re.IGNORECASE,
)

# Softer: an opinion about a show, without the word "review".
WEAK_REVIEW_RE = re.compile(
    r"my thoughts|thoughts on|worth (?:seeing|a watch|the ticket)|should you see"
    r"|go and see|would recommend|highly recommend|don'?t bother"
    r"|\b(?:loved|enjoyed) (?:it|this|every minute)\b",
    re.IGNORECASE,
)

PROMO_RE = re.compile(
    r"giveaway|competition|win (?:tickets|a pair)|discount code|use code"
    r"|tickets? (?:are )?on sale|book now|cast announcement",
    re.IGNORECASE,
)


def post_json(url: str, payload: dict, token: str, timeout: int = 300) -> list:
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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def classify(text: str) -> str | None:
    """Return 'review' for explicit review language, 'opinion' for softer
    opinion, or None when the post is not a review at all."""
    if not text:
        return None
    if STRONG_REVIEW_RE.search(text):
        return "review"
    if PROMO_RE.search(text):
        return None
    if WEAK_REVIEW_RE.search(text):
        return "opinion"
    return None


def fetch_tiktok(token: str) -> tuple[list[dict], int]:
    """Returns (kept reviews, number of raw results paid for)."""
    if not token:
        print("Skipping TikTok: APIFY_TOKEN not set")
        return [], 0

    url = "https://api.apify.com/v2/acts/clockworks~tiktok-scraper/run-sync-get-dataset-items"
    payload = {
        "hashtags": REVIEW_HASHTAGS,
        "profiles": TIKTOK_ACCOUNTS,
        "resultsPerPage": HASHTAG_RESULTS,
        "profileScrapeSections": ["videos"],
        "profileSorting": "latest",
        "excludePinnedPosts": True,
        "shouldDownloadVideos": False,
        "shouldDownloadCovers": False,
        "shouldDownloadSubtitles": False,
        "shouldDownloadAvatars": False,
        "shouldDownloadMusicCovers": False,
        "shouldDownloadSlideshowImages": False,
    }
    items = post_json(url, payload, token)

    results, seen = [], set()
    for item in items:
        vid_url = item.get("webVideoUrl", "")
        if not vid_url or vid_url in seen:
            continue
        text = item.get("text", "") or ""
        author = (item.get("authorMeta") or {}).get("name", "")
        if not is_london_theatre(text, author):
            continue
        signal = classify(text)
        if not signal:
            continue
        pub_dt = parse_iso(item.get("createTimeISO"))
        if not pub_dt or pub_dt < CUTOFF:
            continue
        seen.add(vid_url)
        views = int(item.get("playCount", 0) or 0)
        results.append({
            "platform": "TikTok",
            "title": (text or "TikTok review")[:160],
            "author": author,
            "url": vid_url,
            "published_at": pub_dt.isoformat(),
            "views": views,
            "likes": int(item.get("diggCount", 0) or 0),
            "views_per_day": calc_velocity(views, pub_dt),
            "signal": signal,
        })
    kept = sorted(results, key=lambda x: x["published_at"], reverse=True)[:MAX_PER_PLATFORM]
    return kept, len(items)


def fetch_instagram(token: str) -> tuple[list[dict], int]:
    if not token:
        print("Skipping Instagram: APIFY_TOKEN not set")
        return [], 0

    urls = [f"https://www.instagram.com/explore/tags/{tag}/" for tag in REVIEW_HASHTAGS]
    urls += [f"https://www.instagram.com/{user}/" for user in INSTAGRAM_ACCOUNTS]
    url = "https://api.apify.com/v2/acts/apify~instagram-scraper/run-sync-get-dataset-items"
    payload = {
        "directUrls": urls,
        "resultsType": "posts",
        "resultsLimit": HASHTAG_RESULTS,
        "onlyPostsNewerThan": CUTOFF.strftime("%Y-%m-%d"),
        "addParentData": False,
    }
    items = post_json(url, payload, token)

    results, seen = [], set()
    for item in items:
        post_url = item.get("url", "")
        if not post_url or post_url in seen:
            continue
        caption = item.get("caption", "") or ""
        author = item.get("ownerUsername", "") or ""
        if not is_london_theatre(caption, author):
            continue
        signal = classify(caption)
        if not signal:
            continue
        pub_dt = parse_iso(item.get("timestamp"))
        if not pub_dt or pub_dt < CUTOFF:
            continue
        seen.add(post_url)
        views = int(item.get("videoViewCount") or item.get("videoPlayCount") or 0)
        likes = int(item.get("likesCount", 0) or 0)
        results.append({
            "platform": "Instagram",
            "title": (caption or "Instagram review")[:160],
            "author": author,
            "url": post_url,
            "published_at": pub_dt.isoformat(),
            "views": views,
            "likes": likes,
            "views_per_day": calc_velocity(views if views else likes * 10, pub_dt),
            "signal": signal,
        })
    kept = sorted(results, key=lambda x: x["published_at"], reverse=True)[:MAX_PER_PLATFORM]
    return kept, len(items)


def main() -> None:
    token = os.getenv("APIFY_TOKEN", "").strip()

    reviews: list[dict] = []
    errors: list[str] = []
    raw: dict[str, int] = {}

    for label, fn in [("TikTok", fetch_tiktok), ("Instagram", fetch_instagram)]:
        try:
            kept, scanned = fn(token)
            reviews.extend(kept)
            raw[label] = scanned
        except Exception as exc:  # a dead platform must not lose the other one
            msg = f"{label}: {exc}"
            print(msg)
            errors.append(msg)
            raw[label] = 0

    reviews.sort(key=lambda x: x["published_at"], reverse=True)
    counts = {
        "total": len(reviews),
        "TikTok": sum(1 for r in reviews if r["platform"] == "TikTok"),
        "Instagram": sum(1 for r in reviews if r["platform"] == "Instagram"),
        "explicit": sum(1 for r in reviews if r["signal"] == "review"),
        "opinion": sum(1 for r in reviews if r["signal"] == "opinion"),
    }

    out_dir = Path("docs")
    out_dir.mkdir(exist_ok=True)
    payload = {
        "updated_at": NOW.isoformat(),
        "window_days": DAYS_BACK,
        "cutoff": CUTOFF.isoformat(),
        "hashtags": REVIEW_HASHTAGS,
        "instagram_accounts": INSTAGRAM_ACCOUNTS,
        "tiktok_accounts": TIKTOK_ACCOUNTS,
        "scanned": raw,
        "counts": counts,
        "errors": errors,
        "reviews": reviews,
    }
    (out_dir / "reviews.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {len(reviews)} reviews to docs/reviews.json (scanned {raw})")


if __name__ == "__main__":
    main()
