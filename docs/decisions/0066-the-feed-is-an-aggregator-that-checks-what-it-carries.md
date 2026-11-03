# 0066. The feed is an aggregator that checks what it carries, read inside Episteme

- Date: 2026-11-03
- Status: decided 2026-11-03, built 2026-11-03. Reading inside Episteme: `web/pages.py`, migration db3edfdb2376. Categories, rules, the check and the article bar: `categories.py`, `rules.py`, `worker/check.py`, migration 081292cf2b80. The boilerplate cut: migration 079fc4fa8c82. What has been watched running is in [verification.md](../verification.md).
- Amends: [0047](0047-a-post-stores-its-destination.md) (an aggregate links out to its primary item) and [0063](0063-a-general-news-feed-in-the-sources-language.md) (triage's generous `write` bar).
- Rule: most of the feed is aggregate posts, filtered by the reader's own rules and fact-checked one story at a time by an agent with tools. A story that fails the check is dropped, and a checked post carries its verdict. Every post is read inside Episteme: an aggregate inlines its items' stored content, and the original is a cited source rather than the destination. Every story has one category from a fixed two-level list. An article is reserved for a comprehensive piece covering a whole topic or a major event.

## Context

On 2026-11-03 the reader asked to "pivot to being mostly an aggregator filtered by our own rules and use AI with tools to fact check and filter out crappy content", with Reddit (0065) and "proper categories like google news does". Then: "The full feature articles are reserved for comprehensive pieces of content that would cover an entire topic or major event. With focus on education and usefulness." And: "We will be storing the posts ourselves, not link to outside like we do now. The link will be in the post as a source, but we will 'inline' the content so I don't need to leave episteme." Quotes have their spelling corrected.

What the feed was until then, from the database on 2026-11-03: 1207 published aggregate posts and 448 articles; triage's `write` verdict told the model to be generous, and 801 stories were waiting for the writer. Every aggregate card linked out to its primary item.

## Decision

Each point is the reader's choice from options the agent put to them on 2026-11-03; the rejected options are below.

- **Categories: two levels, Google News' sections.** A fixed closed set of sections, each with fixed sub-sections (Technology > AI), one leaf per story, chosen by triage from an enum the grammar enforces (0027). Categories are separate from topics (0018): topics stay the free vocabulary that preferences are learned against, categories are the navigation.
- **Rules: an editable list on `/tune`.** Plain-language rules stored as rows and handed to triage and to the check, so changing what counts as crap needs no commit.
- **The check runs on every story**, and a failure is dropped while a checked post carries a verdict line. The agent's estimate when the reader chose it: QA, the nearest existing agentic stage, spends 119 s of LLM time per story (90-day mean, `llm_calls`), and the current sources produce about 170 items and 150 stories a day, so roughly 5 hours a night before Reddit adds to it.
- **An article is the exception**: triage's `write` verdict is reserved for a major event or a whole topic, chosen for education and usefulness.
- **A post is read inside Episteme.** The agent's design under that ruling: an aggregate renders itself at `/post/{id}` from its story's stored items, primary first, with each item's original URL in its sources. The items' text is already stored in `source_items`, so copying it into `posts.sections` would be a second copy that drifts when the cluster grows. That means `ck_posts_body_iff_self_rendering` stops being an iff: a post that links out carries no body, and a post that renders itself either carries one or renders its items. The database keeps the first half as `ck_posts_offsite_has_no_body`; `POST_KINDS[kind].renders` states the second. Extraction stores markdown from now on (`ingest/page.py`), and the migration doubled the newlines of the 2723 rss and listing rows stored as one-paragraph-per-line plain text, because markdown runs those lines into a single paragraph; re-fetching the pages would have been one request per stored article. The aggregate summary prompt no longer says the card is everything the reader gets.

## The agent's calls under that ruling

The reader handed the build over on 2026-11-03 ("You may iterate and refine everything on your own"). These are the agent's decisions, not the reader's, each with its reason.

- **The check mints the card.** Triage no longer creates an aggregate post; a kept verdict does (`check.apply_verdict` calls `ensure_aggregate_post`), and a dropped one archives what the story published. The alternative was a feed filter on `check_verdict`, which is a consumer compensating for posts that should not exist yet. Re-triaging a story whose kept verdict still covers its cluster gives it its card back, since nothing would re-check it.
- **What is kept and what is dropped.** `corroborated`, `primary`, `unverified` and `disputed` stay, labelled; `false` and `rejected` go. "Drop + label" was the reader's ruling, and an unconfirmed story is often simply new: dropping it would empty the feed of anything published in the last few hours. `rejected` is the check's own rule enforcement, for what triage let through.
- **A reader-requested story is checked and labelled, never dropped,** and the writer does not wait for its check. The request is the later instruction, for the reason it outranks a block (0037).
- **`predates`.** The 1655 stories published before the check existed were marked with it by the migration, so the feed did not empty overnight. A card wears no verdict for it. Such a story is checked like any other once its cluster grows.
- **The 801 stories in the write queue went back to triage,** to be judged again under the new article bar. None had a published post.
- **Budgets.** Per story 3 searches, 3 fetches, 6 tool turns and 180 s (`check_*` settings); per night `check_budget_seconds` = 3 hours, the gap between the 03:00 run and the 06:00 digest, worked best first by triage's quality score. A story the budget does not reach waits for the next night and leaves the queue once its cluster is older than `cluster_window_days`.
- **Evidence is built in code** from the pages the run fetched and the verdict cited, minus the story's own items, as the writer's further reading is (0007). So a `corroborated` verdict with no evidence is stored as `unverified` (`check.apply_verdict`): the prompt defines it as a source the check found, and nothing it found is behind it. Added after the first live checks on 2026-11-03, when search was unreachable and three stories came back corroborated by the outlets in their own cluster. The note is written in the story's language (0063), since it sits on the card beside a summary in that language.
- **The first eight rules** were inserted by the migration: the skip list triage carried since 0063, plus clickbait and low-effort posts, which the reader named when asking for crap to be filtered out. In the migration rather than `seeds.py`, because a seed fires into an empty table and would bring them back after the reader deleted every one. Rules are numbered by row id, so a model naming the rule a story broke names a row, and `/tune` shows how many stories each has dropped.
- **Categories are backfilled by a stage,** `categorize`, one fast call per published story with none. It stays in the nightly run because in the steady state it costs nothing.
- **A site's own boilerplate is cut where the page is stored.** That was the reader's choice on 2026-11-03, over leaving it and over also keeping templated pages such as SVT Väst's daily "Nyheter från dagen" from clustering across days. The mechanism is the agent's: `ingest/page.py:strip_boilerplate`, a per-host table of the line that opens the boilerplate, with everything from it to the end dropped. A line rather than a CSS selector, because migration 079fc4fa8c82 had to make the same cut in stored text whose markup is gone. SVT's standards blurb is the only entry.
- **Navigation:** `/category/<leaf>` on the web, a chip bar in the app, both from `categories.SECTIONS`. A section's page holds its sub-sections' stories too. A filed post has no category, so it appears only in the whole feed.

## Rejected

- Categories in one level of eight sections, or a set cut to today's 37 sources.
- Rules kept in `llm/prompts.py`, changed by a commit; or code filters alone, with triage's prompt unchanged.
- A selective check (single-source stories, Reddit posts making claims, stories triage doubted), which the agent recommended for its cost. Labelling without dropping.

## Open

A whole-topic article covers more than one story, and `Post.story_id` is NOT NULL with at most one published post per story. How such an article is assembled, and which stories it covers, is undecided. Today triage's `write` bar asks for a major event or a whole topic, and the writer writes it from one story's cluster plus its research.

A night whose check runs its full three hours finishes the pipeline after the 06:00 digest, which then reports the run before it. Moving either cron is the reader's decision.

Images and video stay hotlinked (the constraint in CLAUDE.md), so an inlined page still loads its pictures from the publisher. "Not leaving Episteme" covers the text.
