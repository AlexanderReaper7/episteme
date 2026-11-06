---
name: write-article
description: Write an Episteme article yourself and publish it to the live feed, outside the nightly pipeline. Use when asked to write an article, feature or post for the feed, or to rewrite one already filed this way.
---

# Writing an article for the feed

The agent is the writer here, in place of the pipeline's main model. The tool is `episteme.handwritten` and the reasons are decision 0067. Everything runs against the live stack: the `web` container mounts `~/Projects/selfhosting/episteme/src`, so a change to the tool reaches it only after that clone is pulled (`git -C ~/Projects/selfhosting/episteme pull --ff-only ~/Projects/episteme main`).

```sh
X="docker compose exec -T web python -m episteme.handwritten"
$X story <item_id>...     # embed and cluster these items as the pipeline would
$X show <story_id>        # the writer's seed: item texts, media, language, categories
$X file < draft.json      # validate, fetch further reading, publish
```

Drafts and research files go in the session's scratchpad.

## 1. Choose the stories

Pick a story the way the writer's prompt (`WRITER_AGENT_SYSTEM` in `llm/prompts.py`) describes one: a major event or a whole topic, where the reader needs background and explanation. Several outlets covering it, or one long piece that opens a subject, are both good signs. Find candidates in `source_items` by title and date; items newer than the last pipeline run have `story_id` NULL.

Run `story` on every item that covers the event, across outlets and languages. Then write about the story the clusterer made. Items it keeps apart stay apart, and they make good further reading. Thin feed items (Ekot's are a few hundred characters) rarely cluster with anything.

Done when each chosen story has an id, and `story` has printed which language it is written in. That is the primary item's language, and the article and its card are written in it.

## 2. Research

Read `show`'s output whole, then go past it: the primary source (the agency's alert, the central bank's decision, the paper), and coverage that adds facts. A PDF fetched with WebFetch comes back as a binary file saved under the session's tool results; copy it into its own directory and run `pdftotext -layout` on it.

The rule is the writer's rule 1: every fact in the article is in a story item, in another stored item, or in a page fetched in this session. Facts the agent knows from training but has not fetched stay out, however certain. Keep a note of which source carries each number; the draft's `notes` field records the strongest ones.

Done when every section planned for the article has its facts in hand, with a source for each.

## 3. Write the draft

The draft is a JSON object whose schema is `HandwrittenArticle` in `src/episteme/handwritten.py`: a `PostDraft` (title, difficulty, topics, sections, `further_reading_urls`) plus `story_id`, `model` (the agent's own model id, which the page shows as the author), `category` (one of the leaves `show` lists), `reason`, `notes` and `summary`.

- The body follows the writer's prompt rules 1 to 5, the quiz included. Section types and their fields are the `Section` union in `llm/schemas.py`. No `sources` section: it is built from the story's items.
- `summary` is the feed card, held to `ARTICLE_SUMMARY_SYSTEM`: three or four sentences that stand alone, ending on punctuation.
- `topics` are English labels from the `topics` table, whatever the article's language. A label that does not fold onto the vocabulary is dropped when filed.
- `further_reading_urls` are pages read in step 2 that a reader would want, and stored items from other stories. `file` fetches each one from inside the container and refuses the draft if one returns no text.
- In a chart, a nominal axis is sorted alphabetically. Use horizontal bars (quantitative `x`, nominal `y`) with labels whose alphabetical order is the order meant.

Then read the draft against the sources, one claim at a time. Three slips caught on the first day: a broadcaster's narration quoted as the interviewee's words, a title true of one index (KPI 0.9 %) and false of the one the article is about (KPIF 1.1 %), and background details from memory with no fetched source behind them.

Check the draft before filing: `uv run python -c "import sys; from episteme.handwritten import HandwrittenArticle as H; H.model_validate_json(open(sys.argv[1]).read())" draft.json`.

## 4. File and look at it

`$X file < draft.json` prints the post id and the topics kept. Then screenshot the page at the reader's width and look at every section:

```sh
playwright screenshot --browser chromium --viewport-size=2560,1400 --wait-for-timeout=5000 --full-page http://127.0.0.1:8200/post/<id> post.png
```

Mermaid diagrams and charts render in the browser, so the page is the only place a broken one shows. To correct anything, edit the draft and file it again: the earlier post is archived and the new one published.

Done when every section renders, the card appears in `GET /api/feed`, and the footnote names the model.

## What happens next

The pipeline treats the article like one it wrote. When it runs, the fact check judges the story if it is still inside the cluster window and can archive the article, QA reviews it with the main model and may edit it (an edit has `summarize` rewrite the card), and `score` ranks it against the profile.
