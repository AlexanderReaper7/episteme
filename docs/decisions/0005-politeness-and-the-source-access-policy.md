# 0005. Politeness toward sources is hard, and blocked sources are worked around without raising volume

- Date: 2026-07-17 (policy), 2026-07-18 (per-source pacing)
- Status: accepted
- Amended by: [0065](0065-reddit-is-read-through-the-readers-own-session.md), 2026-11-03: Reddit is read through the reader's session despite its robots.txt; every other host keeps the robots.txt line, now checked in code for pages a Reddit post links to.
- Amended 2026-11-03: a 403 that escalation does not get past cools the source down as a 429 does, and the block survives a stronger mode failing some other way.
- Amended 2026-12-26: one fetch has a total time limit and a cap on its decoded size; a link found in fetched content is fetched from public addresses only, and the throttle now covers redirects; a 400 and a timeout cool a source down as a block does; a bot-check page is a refusal whatever its status; a stronger mode that did not work is not kept; a host that refuses every reader its articles is not asked for them.
- Rule: all source HTTP goes through `polite_get`. Never raise request volume. Never fetch a robots.txt-disallowed path.

## Context

Episteme polls other people's servers continuously and forever, for one reader. The cost of being impolite is borne by someone who gets nothing out of this, and the site that blocks us is a site we lose permanently.

Separately, some publishers block or degrade an honest client, so "be polite" and "actually get the content" pull against each other.

## Decision

Every source request goes through `ingest/http.py:polite_get`:

- one global throttle, minimum 2s gap, drawn ~N(3s, 1s), applied before every request
- the throttle covers a redirect as it does a first request. Until 2026-12-26 only the research tool's fetches did, because the client followed the rest by itself
- `public_only=True` for a URL that a feed, a listing, a Reddit post or a model wrote: every request, redirects included, goes to an address `ingest/addresses.py` found to be public. The process can reach the host's services and the tailnet, and only the research tool checked this before 2026-12-26. The configured feed and listing URLs are the reader's own and are not checked. `browser` mode is checked on its first URL alone, since Chromium resolves names and follows redirects itself
- conditional GETs, with ETag and Last-Modified persisted on `Source`
- a block sets a persisted per-source `cooldown_until`, honoring `Retry-After`: a 429, or a 403 still answered after escalation (`worker/tasks.py:cooldown_seconds`). A 400 and a timeout set it too, since 2026-12-26: in the week before, Phys.org answered 400 and Sky & Telescope timed out on every read, and with the queue's two retries each was asked 1008 times. A source that times out once is therefore read again after an hour and not at once; of 13,064 successful reads that week the retries had rescued three. A 5xx and a refused connection still go to the retry.
- a page that is a bot check counts as a 403 even when it answers 200 (`ingest/http.py:BotCheck`), so it is never stored as an article's text. TechPowerUp began answering its article pages with one on 2026-12-26 and four were stored. Its feed is not checked and carries a picture and most of each article, and that is what its items now show. The agent did not send a browser to get past the check: the site's robots.txt allows the paths but says that scraping them by automated means needs its written permission
- a host that refuses every automated reader its article pages is not asked for them (`unread_page_hosts`, read by `ingest/page.py:extract_url` and the research tool's `fetch_page`; the user, 2026-12-26). Phys.org is the only one: all 1,968 of its articles stored by then had failed, each at the cost of a request, while its feed on the same host is served. Its items carry the feed's summary, as they always have. Its refusal page asks a bot to name itself with a contact address; the agent proposed not asking for the pages over sending one
- an escalated mode is kept when it worked, or when it was blocked and a stronger one is left to try. Until 2026-12-26 it was kept whatever happened, so a 429 on `impersonate` left Phys.org in `browser`, which its server answers with a 400, and the source stored nothing for seven weeks while `impersonate` read its feed Until 2026-11-03 only a 429 did, and only when the escalated attempt also answered 429, so a refusal was retried by the job queue twice more and again on the next half-hourly run. In the week to 2026-11-03 that was 543 attempts on Phys.org, which 429s `impersonate`, and 912 on Sky & Telescope, which answers a Cloudflare challenge in every mode and stored nothing after 2026-10-02: each attempt one request in `impersonate` and one in the browser, whose mode was never persisted because it failed too.
- one fetch ends after `http_total_timeout_seconds` (120), and its body is dropped past `http_max_response_bytes` (32 MB, counted after decompression). Measured 2026-12-26: httpx's 20 s timeout restarts with every byte, so a reply sent one byte a second was still being read after it, and a 1.7 MB gzip reply unpacked to 400 MB and took the process to 1237 MiB. The worker runs one job at a time, so one such reply holds up everything. Both numbers are the agent's, set far above what a source answers: the longest article stored by then is 197 kB

The user's standing policy for a source that fails or returns degraded content: use any **non-destructive** means to make it work. Non-destructive excludes spamming and high volume. TLS impersonation, and a headless browser if it comes to that, are in scope. Two hard lines: never raise request volume, the throttle and the cooldowns stay; and never fetch a robots.txt-disallowed path, reading robots.txt's literal bytes rather than a summary of them.

Two per-source keys were added after repeated Phys.org 429s at global pacing: `min_request_gap_seconds` adds per-host spacing on top of the global throttle, leaving other hosts unaffected, and `fetch_interval_minutes` makes scheduled `ingest_all` poll that source less often than the cron fires. A manual `ingest_source` defer still forces a fetch.

## Consequences

New adapters must use `polite_get`, which returns a transport-agnostic `FetchResponse` and raises `FetchError` on status >= 400.

Never run `docker compose down -v` casually: re-ingesting re-fetches every article from every source, which converts a careless volume command into exactly the thing this policy forbids.
