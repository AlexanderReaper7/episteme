# 0065. Reddit is read through the reader's own session

- Date: 2026-11-03
- Status: decided 2026-11-03, adapter built, not yet watched running (no session cookie configured yet)
- Amends: [0005](0005-politeness-and-the-source-access-policy.md), for Reddit only. The throttle, the cooldowns and the rule against raising volume all stand. What changes is that one site's robots.txt no longer decides whether it is read.
- Rule: a `reddit` source is one subreddit. Its requests carry the reader's logged-in session (`REDDIT_COOKIE`), and that cookie goes to the Reddit host and nowhere else. A login page or any non-JSON answer raises `RedditLoginRequired`; it never parses as an empty listing. The stored item is the thread, at its www.reddit.com permalink.

## Context

The reader asked for Reddit, read through their own account and the subreddits they choose. Three measurements on 2026-11-03:

- robots.txt is `User-agent: *` / `Disallow: /` on www.reddit.com, old.reddit.com and oauth.reddit.com. Under 0005 that put all of Reddit out of reach, which is why r/LocalLLaMA was left out in 0063.
- Anonymous reads are closed. `www.reddit.com/r/LocalLLaMA/top.json` and `.../top/.rss` answer 403 "blocked by network security" to curl_cffi with a Chrome fingerprint; old.reddit.com redirects the same `.json` to `/login/?reason=lor2`. In 0063 the `.rss` had answered 403 to an honest client too.
- The Data API is no route either. Reddit's r/redditdev announcement of 2025-11-11, as quoted by redditapis.com, closed self-service access: every new OAuth client needs approval under the Responsible Builder Policy. The same site reports the request form closing on 2026-10-31. Neither was confirmed on a Reddit page; the policy page answered 403 to the fetch.

## Decision

The reader ruled on 2026-11-03: "We will scrape reddit. Using my reddit account and subreddits I have chosen. Build it general for now." (spelling corrected). The ruling is about Reddit. Every other site still gets 0005's robots.txt line, including every page a Reddit post links to (below). "General" is read as: any subreddit, configured per row, with nothing specific to one community in the code.

- **One source per subreddit**, so each keeps its own `enabled` flag, credibility rating, cooldown, `fetch_interval_minutes` and hide-source control, the same as a feed.
- **The cookie is a setting**, `reddit_cookie`, the whole `Cookie` header copied from a logged-in browser. `ingest/reddit.py:_reddit_get` is the only function that sends it. It takes a path, not a URL, so it cannot be handed another host, and it follows no redirect, so the cookie cannot follow one off Reddit. A linked page goes through `page.extract_url`, which is never given headers. A `browser`-mode Reddit source is read with `impersonate` instead, because Chromium would send the header with every request the page makes.
- **A login wall is a failure, never an empty listing.** An expired cookie is answered with a login page at status 200, and a parser that found no posts in it would record a quiet subreddit for as long as the cookie stayed expired. 0054 was the same trap with a stale menu page.
- **The thread is the item**, the reader's choice over storing the linked article. Its URL is the `www.reddit.com` permalink whichever host fetched it, so the hash does not depend on `reddit_base_url`. Its text is the self text or the linked article, then the top comments under a heading that names them as Reddit users' comments, because the comments are where a wrong title gets corrected and the fact check (0066) needs them. Clustering joins the thread to the outlets covering the same thing.
- **The listing's own fields filter before anything is fetched**: stickied, removed, NSFW unless `include_nsfw`, `min_score`, `exclude_flairs`, and an age bound of `cluster_window_days`. A post that fails `min_score` is not stored, so the next poll sees it again with its higher score; this is also why `since` is not applied, since `last_fetched_at` would exclude exactly the posts whose score has grown since.
- **A linked page keeps 0005**: `ingest/robots.py` reads the host's robots.txt through `polite_get`, applies its `*` group the way 0063 ruled for Ekot, and caches the answer for a day. A disallowed page is not fetched and the item keeps its Reddit text alone.

## Load

One listing request per subreddit per poll, then per NEW post: one comments request, and for a link post the linked host's robots.txt (once a day per host) and the page. All through the global throttle. At the 30-minute cron and `limit` 25 that is 48 listing requests a day per subreddit, and `fetch_interval_minutes` lowers it.

## Rejected

- **The Data API.** Closed to new clients without approval, see above.
- **A public mirror or RSS bridge** (Redlib, RSS-Bridge). It fetches Reddit itself, so it moves the same requests to a third party's server and adds one more service that can vanish.
- **Storing the linked article as the item.** Its URL dedupes exactly against an RSS item for the same page, but then a thread whose article is already stored brings neither its score nor its comments without a new table.
- **The account's subscriptions as the source list.** One row per subreddit gives each its own controls; reading the subscriptions can be added on top later.

## Consequences

Reddit can suspend an account it decides is automated. The risk sits on the reader's own account.

The cookie expires. When it does, every Reddit source fails its ingest job with `RedditLoginRequired` until a new one is in `.env`, and the failures are kept 90 days on `/admin/jobs` (0032).

## Verification

`tests/test_reddit.py` covers parsing, the filters, comment selection, the login wall, and that the cookie is refused for another host. Nothing has been watched against Reddit itself: there is no cookie yet.
