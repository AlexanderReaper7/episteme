# 0067. An article can be written outside the pipeline, and is stored by the writer's own code

- Date: 2026-11-06
- Status: built and used 2026-11-06: posts 1697, 1698 and 1701 written by claude-opus-5-5 and live in the feed
- Amends: [0050](0050-one-stage-writes-every-feed-card.md), for this path only: a handwritten article brings its own card.
- Rule: an article written by an agent in a session goes in through `episteme.handwritten`, which clusters with `pipeline.cluster_item`, validates the draft as a `PostDraft` and stores it with `pipeline.publish_article`, the writer's own storage step. `posts.model_used` names the model that wrote it. The procedure is the `write-article` skill (`.claude/skills/write-article/SKILL.md`).

## Context

On 2026-11-06 the user asked the agent to write a few articles itself, and then to write down how, for later use. The pipeline had been paused by hand since 2026-10-18, so about 3,000 items ingested since then had no embedding and no story, and nothing newer than 2026-10-18 could be written about through the pipeline at all.

A post needs more than a body. The writer's path enforces the section union and the mandatory quiz (0025), the media closed set (0013), sources built from the story's items and further reading built from a fetch log (0007), a story to belong to, and, for the feed to show it, a card summary (0050). Rows written by hand in SQL would carry none of those checks.

## Decision

The agent chose the following on 2026-11-06. The user asked for the articles and for the procedure; the user has not ruled on the card exception or the QA question below.

- **The writer's storage step is one function.** `publish_article` is the end of `write_posts`, moved out unchanged: media sanitized against the story's items, the `sources` section built from them, further reading appended, the story's earlier published post archived, the article inserted, the story marked `written`. Both paths call it, so a handwritten article cannot be stored differently from a written one.
- **The story comes from the clusterer, not from the agent.** `story <item ids>` embeds the named items with the embed stage's text (`pipeline.embed_text`) and runs `cluster_item` on them in publish order, so they land where the pipeline would have put them. The agent writes about the story the clusterer made. On the first day it kept 6 of 14 freezer-attack items apart from the main story, and all seven Riksbank items apart from each other, because Ekot's feed items are a few hundred characters each. Forcing them together would have made a story the next cluster run would not have made.
- **Further reading is fetched again by the tool.** There is no fetch log in code for an agent working in a session, so `file` fetches each of the draft's `further_reading_urls` through `research.fetch_page`, the writer's fetch, and refuses the draft if one returns no text. The section is then built from those fetches by `_further_reading_section`. This is weaker than 0007: it proves the page exists and gives its real title, not that the agent read it. The skill holds the agent to having read it.
- **The card is written by the author.** The draft carries `summary`, validated by `CardSummary` and held to `ARTICLE_SUMMARY_SYSTEM`, and `file` stamps `summarized_at`. `summarize` stops at a pause, and running it would load the fast model onto the GPU the user had paused the pipeline to keep free, so leaving the card to it would have left the articles out of the feed for as long as the pause lasts. 0050's reason for a single author still holds: the card is written from the finished body, after the body is done. Staleness still works, since a cluster that grows past `summarized_at` sends the post back to `summarize`.
- **Topics fold onto the vocabulary and mint nothing.** `resolve_entries(..., allow_new=False)`, because minting can ask the fast model. A label that does not fold is dropped and printed.
- **The pipeline's other decisions are recorded as the author's.** `triage_decision` is `write`, `triage_reason` is the draft's `reason`, `category` the draft's choice, and `research_notes` holds the fetch log and the draft's `notes`. `origin` stays `ingest`: `user` means a reader request through the assistant (0037), which this is not.
- **The check and QA are left to the pipeline.** `check_verdict` stays NULL, so the next check inside the cluster window judges the story like any other and can still archive the article. `quality_score` stays NULL, so QA reviews it with the main model like every article, and a QA edit sends the card back to `summarize`.
- **The page names the author.** The article footnote said "Written by a local model (model)", which was false for these. It now says "Written by (model)", on the web page and in the Android app.

## Rejected

- **Inserting rows with SQL.** None of the writer's checks would run, and the sources section would be whatever the agent typed.
- **Running the embed and cluster stages for the backlog.** The pause is the user's, and `embed_new_items` stops at it anyway. Embedding only the items an article needs is a few calls on the CPU embedder.
- **A story assembled from the items the agent chose.** See the clusterer above.

## Verification

Live, 2026-11-06. `story` made stories 2579 (8 items), 2585 (2) and 2589 (1) from 25 named items in about 10 s each. `file` published posts 1697 (freezer attacks, English), 1698 (Swift's reentry, English) and 1699 (the Riksbank's rate hike, Swedish), fetching 5, 5 and 6 further-reading pages from inside the web container. 1697 was first in `/api/feed`. Screenshots in Chromium at 2560x1400 showed every section rendered, the Mermaid flowchart included. Two defects showed on the pages: the Riksbank chart's bars sorted alphabetically with unreadable rotated labels, and the footnote's "local model". The chart was redone as horizontal bars and the article filed again; the rewrite path archived 1699 and then 1700, leaving 1701 published. Tests: `tests/test_handwritten.py` covers the draft's refusals (no quiz, unknown category, a card ending mid-sentence, no author). The Android footnote change is not built or installed.
