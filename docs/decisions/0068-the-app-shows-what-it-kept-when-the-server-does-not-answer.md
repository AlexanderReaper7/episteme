# 0068. The app shows what it kept when the server does not answer

- Date: 2026-11-08
- Status: built 2026-11-08, watched on the emulator against the live server; not yet on the phone
- Amends: [0061](0061-the-phone-gets-a-native-reader.md), the app's reads keep their answers on the phone.
- Rule: the API's reads go through their own OkHttp client, with OkHttp's cache in `cacheDir/answers` and `data/KeptAnswers.kt` in front of it. A read asks the server first and shows the kept answer only when the server gives none. Coil's image client stays apart: an image host that is down says nothing about the server.

## Context

The user asked for the app to show the old data when there is no network, the day the same was built for fin's Android app. Before this, the app opened without a network showed an error where the feed was, and a card opened offline showed an error where the article was. The phone reaches the server over the tailnet, so a train, a flight or Tailscale reconnecting is enough.

## Decision

**OkHttp's cache keeps the answers; an interceptor decides when one shows.** The JSON the server sends carries no `Cache-Control`, so OkHttp stores each 200 to a GET and never serves it fresh: every read still goes to the server. `KeptAnswers`, an application interceptor, asks the cache with `FORCE_CACHE`, which serves a stored answer however old, when the server gives none: no connection, a connection cut, or a gateway's 502, 503 or 504 in front of a web container that is down. A refusal, a 4xx, is the server's answer and shows as before. A 404 replaces the kept answer, as HTTP says. The cache takes at most 32 MB, the least recently used going first, in the cache directory, which Android leaves out of backups and may empty when short of space.

**For 30 s after a call got no answer, a read with a kept answer shows it without asking** (`OFFLINE_MS`). Without it, every screen opened offline would wait for OkHttp's 10 s connect or read timeout first, since a tunnel with no network neither refuses nor answers.

**The screens say so.** While a screen shows a kept answer and the server has not answered since, the feed, the article's top bar and the launcher panel show "No answer from Episteme: showing what it sent at 2026-11-08 22:15", with the time the oldest kept answer shown was fetched, in the warn colour (`ui/StaleLine.kt`).

**The app finds out when the server is back.** While kept answers show and the app or the panel is on screen, `Api.watchServer` asks `/health` every 5 s, past the cache. Its first answer clears the line and emits `Api.back`, and the feed, the section bar, the open article with its feedback and voices, and Glance fetch again. The web has htmx's polling for this; the app had nothing that asks on its own.

## Rejected

- **Kept answers first, the server's after.** Every view model would take two answers for each read.
- **A store of our own, keyed by call, as fin's is.** fin's client pages through lists and asks for the last days by a date, so it keeps typed answers per call. Here every read is one URL, the feed's next page is asked for by the cursor in the kept page, so the same URLs come back, and OkHttp's cache already keeps answers by URL on disk, with a size limit and validators.
- **The same client for images.** Coil's banners come from the sources' own hosts. Through the interceptor, one host that is down would have marked the server as gone, and the banners would have pushed answers out of the 32 MB.
- **Caching the WebView pages.** `/tune`, `/admin` and `/c/matsedel` are the web's own pages, temporary in the app (0061), and htmx's requests in them would fail anyway. Matsedel's week reaches the panel through Glance's JSON, which is kept.
- **A service worker for the web.** Server-rendered pages with no script layer to hold data, and CLAUDE.md's manifest has no worker by design.

## Consequences

The phone holds up to 32 MB of what the app read from the server. Opened through Tailscale without a network, the first screen waits OkHttp's 10 s before its kept answer shows, and the rest show at once. A screen never opened, a page of the feed never scrolled to and a section never chosen have nothing kept and fail as before. A like, a narration and the assistant need the server as before. While kept answers show, the app asks `/health` every 5 s; the panel and the activity each ask while on screen, and nothing asks in the background.

## Verification

- `android/app/src/test/java/net/episteme/app/data/KeptAnswersTest.kt`, against a socket server on a local port: a kept answer shows after the server is gone, dated within the time it was fetched; a read never answered and a POST fail as before; a 503 shows the kept answer, and within the 30 s the next read asks nothing, while past them it asks again; a silent server shows the kept answer after the read timeout; a 404 is the server's answer and clears the line; the probe goes past the kept answers, and its 200 clears the line and emits `back` once. With the 30 s window removed, the server was asked 3 times where 2 were expected.
- 2026-11-08, the emulator (API 37) with a debug build against the live server through `adb reverse`: the feed and an article opened and kept; the reverse removed and the app started again showed the kept feed with the line, and the kept article with the line in its top bar. The reverse restored, the probe's `/health` reached the server 3.5 s later, the line was gone, and within 0.25 s the app fetched `/api/feed`, `/api/categories`, `/api/glance`, `/api/voices`, `/api/posts/1701` and its feedback. The emulator refuses at once with the reverse removed; the 10 s of a silent tunnel is only in the test, at its 1 s read timeout.
