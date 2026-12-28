"""Weekly pull of London theatre reviews from Instagram and TikTok.

Kept separate from fetch_videos.py so that a reviews failure cannot break the
videos view: each script writes its own JSON file and reports its own errors.
The London/theatre test and the Apify helpers are shared with fetch_videos.py.

What counts as a review here: a post published in the last 7 days that is
about London theatre AND carries review language (review, rating, verdict,
stars, "worth seeing", ...). A cast announcement, ticket promo, generic stagey
clip or a "year in review" round-up is dropped.

Result counts are kept small on purpose: Apify's free plan is $5 of usage a
month and a month can have five Mondays, so every weekly run has to fit in
about 80 cents.
"""
import json
import os
import re
import urllib.request
from pathlib import Path

from fetch_videos import (
    CUTOFF,
    DAYS_BACK,
    NOW,
    calc_velocity,
    is_london_theatre,
    parse_iso,
)

# Hashtags theatre reviewers actually use.
IG_REVIEW_HASHTAGS = [
    "theatrereview",
    "theatrereviews",
    "westendreviews",
    "londontheatrereviews",
]

# Reviewers often tag only the big London tags, so TikTok gets those too.
TIKTOK_REVIEW_HASHTAGS = [
    "theatrereview",
    "theatrereviews",
    "westendreviews",
    "londontheatrereviews",
]

# Search is better targeted than a hashtag feed: people who post a review
# usually say "review" in the caption, not only in the tags.
TIKTOK_SEARCH_QUERIES = [
    "west end theatre review",
    "london theatre review",
]

# Critics, blogs and review outlets. A handle that does not exist or has
# nothing new simply returns nothing; the run records what came back.
INSTAGRAM_ACCOUNTS = [
    "westendmusicalsuk",
    "westendwilma",
    "londontheatre1",
    "whatsonstage",
]

TIKTOK_ACCOUNTS = [
    "thesetheatrethoughts",
    "flower.theatre",
    "whatsonstage",
]

HASHTAG_RESULTS = 15   # TikTok: per hashtag
SEARCH_RESULTS = 12    # TikTok: per search query
PROFILE_RESULTS = 6    # TikTok: per account
IG_HASHTAG_RESULTS = 15   # Instagram: per hashtag
IG_PROFILE_RESULTS = 8    # Instagram: per account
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

# Round-ups and recaps that use the word "review" but are not show reviews.
NOT_REVIEW_RE = re.compile(
    r"year in review|in review of (?:the )?year|theatre unwrapped|year wrapped"
    r"|\bwrapped\b",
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
    opinion, or None when the post is not a show review at all."""
    if not text:
        return None
    if NOT_REVIEW_RE.search(text):
        return None
    if STRONG_REVIEW_RE.search(text):
        return "review"
    if PROMO_RE.search(text):
        return None
    if WEAK_REVIEW_RE.search(text):
        return "opinion"
    return None


def keep(item: dict, drops: dict) -> str | None:
    """Shared decision: is this item a London theatre review from this week?"""
    text, author = item["text"], item["author"]
    if not is_london_theatre(text, author):
        drops["not_london_theatre"] += 1
        return None
    signal = classify(text)
    if not signal:
        drops["not_review"] += 1
        return None
    if not item["published"] or item["published"] < CUTOFF:
        drops["too_old"] += 1
        return None
    return signal


def fetch_tiktok(token: str) -> tuple[list[dict], int, dict]:
    drops = {"not_london_theatre": 0, "not_review": 0, "too_old": 0, "duplicate": 0}
    if not token:
        print("Skipping TikTok: APIFY_TOKEN not set")
        return [], 0, drops

    url = "https://api.apify.com/v2/acts/clockworks~tiktok-scraper/run-sync-get-dataset-items"
    payload = {
        "hashtags": TIKTOK_REVIEW_HASHTAGS,
        "searchQueries": TIKTOK_SEARCH_QUERIES,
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
    for raw in items:
        vid_url = raw.get("webVideoUrl", "")
        if not vid_url or vid_url in seen:
            drops["duplicate"] += 1
            continue
        seen.add(vid_url)
        pub_dt = parse_iso(raw.get("createTimeISO"))
        signal = keep({
            "text": raw.get("text", "") or "",
            "author": (raw.get("authorMeta") or {}).get("name", ""),
            "published": pub_dt,
        }, drops)
        if not signal:
            continue
        views = int(raw.get("playCount", 0) or 0)
        results.append({
            "platform": "TikTok",
            "title": (raw.get("text") or "TikTok review")[:160],
            "author": (raw.get("authorMeta") or {}).get("name", ""),
            "url": vid_url,
            "published_at": pub_dt.isoformat(),
            "views": views,
            "likes": int(raw.get("diggCount", 0) or 0),
            "views_per_day": calc_velocity(views, pub_dt),
            "signal": signal,
        })
    kept = sorted(results, key=lambda x: x["published_at"], reverse=True)[:MAX_PER_PLATFORM]
    return kept, len(items), drops


def fetch_instagram(token: str) -> tuple[list[dict], int, dict]:
    """Two cheap pulls: review hashtags (reels) and the critic accounts."""
    drops = {"not_london_theatre": 0, "not_review": 0, "too_old": 0, "duplicate": 0}
    if not token:
        print("Skipping Instagram: APIFY_TOKEN not set")
        return [], 0, drops

    scanned = 0
    results, seen = [], set()

    # 1. Review hashtags, reels only (the freshest content on Instagram).
    try:
        items = post_json(
            "https://api.apify.com/v2/acts/apify~instagram-hashtag-scraper/run-sync-get-dataset-items",
            {
                "hashtags": IG_REVIEW_HASHTAGS,
                "resultsType": "reels",
                "resultsLimit": IG_HASHTAG_RESULTS,
            },
            token,
        )
        scanned += len(items)
        for raw in items:
            post_url = raw.get("url", "")
            if not post_url or post_url in seen:
                drops["duplicate"] += 1
                continue
            seen.add(post_url)
            pub_dt = parse_iso(raw.get("timestamp"))
            signal = keep({
                "text": raw.get("caption", "") or "",
                "author": raw.get("ownerUsername", "") or "",
                "published": pub_dt,
            }, drops)
            if not signal:
                continue
            views = int(raw.get("videoViewCount") or raw.get("videoPlayCount") or 0)
            likes = int(raw.get("likesCount", 0) or 0)
            results.append({
                "platform": "Instagram",
                "title": (raw.get("caption") or "Instagram review")[:160],
                "author": raw.get("ownerUsername", "") or "",
                "url": post_url,
                "published_at": pub_dt.isoformat(),
                "views": views,
                "likes": likes,
                "views_per_day": calc_velocity(views if views else likes * 10, pub_dt),
                "signal": signal,
            })
    except Exception as exc:
        print(f"Instagram hashtags: {exc}")
        drops["error_hashtags"] = str(exc)[:200]

    # 2. The named critic/creator accounts.
    try:
        urls = [f"https://www.instagram.com/{user}/" for user in INSTAGRAM_ACCOUNTS]
        items = post_json(
            "https://api.apify.com/v2/acts/apify~instagram-scraper/run-sync-get-dataset-items",
            {
                "directUrls": urls,
                "resultsType": "posts",
                "resultsLimit": IG_PROFILE_RESULTS,
                "onlyPostsNewerThan": CUTOFF.strftime("%Y-%m-%d"),
                "addParentData": False,
            },
            token,
        )
        scanned += len(items)
        for raw in items:
            post_url = raw.get("url", "")
            if not post_url or post_url in seen:
                drops["duplicate"] += 1
                continue
            seen.add(post_url)
            pub_dt = parse_iso(raw.get("timestamp"))
            signal = keep({
                "text": raw.get("caption", "") or "",
                "author": raw.get("ownerUsername", "") or "",
                "published": pub_dt,
            }, drops)
            if not signal:
                continue
            views = int(raw.get("videoViewCount") or raw.get("videoPlayCount") or 0)
            likes = int(raw.get("likesCount", 0) or 0)
            results.append({
                "platform": "Instagram",
                "title": (raw.get("caption") or "Instagram review")[:160],
                "author": raw.get("ownerUsername", "") or "",
                "url": post_url,
                "published_at": pub_dt.isoformat(),
                "views": views,
                "likes": likes,
                "views_per_day": calc_velocity(views if views else likes * 10, pub_dt),
                "signal": signal,
            })
    except Exception as exc:
        print(f"Instagram accounts: {exc}")
        drops["error_accounts"] = str(exc)[:200]

    kept = sorted(results, key=lambda x: x["published_at"], reverse=True)[:MAX_PER_PLATFORM]
    return kept, scanned, drops


def main() -> None:
    token = os.getenv("APIFY_TOKEN", "").strip()

    reviews: list[dict] = []
    errors: list[str] = []
    scanned: dict[str, int] = {}
    drops: dict[str, dict] = {}

    for label, fn in [("TikTok", fetch_tiktok), ("Instagram", fetch_instagram)]:
        try:
            kept, count, drop_stats = fn(token)
            reviews.extend(kept)
            scanned[label] = count
            drops[label] = drop_stats
        except Exception as exc:  # a dead platform must not lose the other one
            msg = f"{label}: {exc}"
            print(msg)
            errors.append(msg)
            scanned[label] = 0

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
        "hashtags": TIKTOK_REVIEW_HASHTAGS,
        "instagram_hashtags": IG_REVIEW_HASHTAGS,
        "instagram_accounts": INSTAGRAM_ACCOUNTS,
        "tiktok_accounts": TIKTOK_ACCOUNTS,
        "tiktok_searches": TIKTOK_SEARCH_QUERIES,
        "scanned": scanned,
        "drops": drops,
        "counts": counts,
        "errors": errors,
        "reviews": reviews,
    }
    (out_dir / "reviews.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {len(reviews)} reviews to docs/reviews.json (scanned {scanned}, drops {drops})")


if __name__ == "__main__":
    main()
