"""aggregates render their items inline

An aggregate is read inside Episteme (0066): `/post/{id}` renders its story's
stored items instead of redirecting to the primary item's URL. Two changes, one
per table, both data the diff cannot see:

1. `posts`: every aggregate's `href` goes to NULL, and the CHECK that tied a body
   to rendering yourself stops being an iff. An aggregate renders itself with no
   `sections`, which only a join to `source_items` could check, so what is left
   is the half the columns can state: a post with an href carries no body.
   `ck_posts_body_iff_self_rendering` is dropped BEFORE the update, because every
   updated row violates it, and `ck_posts_offsite_has_no_body` is added after.
2. `source_items`: extraction now stores markdown (`ingest/page.py`), where a
   paragraph ends at a blank line. Every stored page so far is trafilatura's plain
   text, one paragraph per line, which markdown would run together into a single
   paragraph on the page. Doubling each newline converts it. Only rows with a
   newline and no blank line, so a row already in markdown is left alone, and
   only the adapters that extract pages: `rss`, `listing`, `manual`. Matsedel's
   rows are its own reader's input (0046) and are not touched. Re-fetching the
   pages instead would be one request per stored article (0005).

Reviewed 2026-11-03, whole file read. Hand-written from `new --empty`, no
autogenerate involved. Measured against the live database before writing it, at
revision 45408ef45125: 1207 aggregates, every one with an href and `sections` an
empty array; 451 articles with no href and a non-empty array; 35 filed posts with
an href and an empty array. So no row violates the new CHECK. 2434 rss rows and
289 listing rows hold a newline and no blank line, and no rss or listing row
holds a blank line at all. Embeddings are not recomputed: they were taken over
the same words.

The downgrade restores each aggregate's href from its primary item exactly as
499afada00fa backfilled it, and halves blank lines back to newlines. That second
step is lossy for anything extracted as markdown after this revision, whose
headings and lists keep their markdown syntax as plain text.

Revision ID: db3edfdb2376
Revises: 45408ef45125
Create Date: 2026-11-03 11:35:57.740750
"""

import sqlalchemy as sa
from alembic import op

revision = "db3edfdb2376"
down_revision = "45408ef45125"
branch_labels = None
depends_on = None

OLD_CHECK = "ck_posts_body_iff_self_rendering"
OLD_SQL = "(href IS NULL) = (jsonb_typeof(sections) = 'array' AND jsonb_array_length(sections) > 0)"
NEW_CHECK = "ck_posts_offsite_has_no_body"
NEW_SQL = (
    "href IS NULL OR NOT (jsonb_typeof(sections) = 'array' AND jsonb_array_length(sections) > 0)"
)
EXTRACTING = "SELECT id FROM sources WHERE type_name IN ('rss', 'listing', 'manual')"


def _stranded(sql: str) -> None:
    """Name the rows a CHECK would reject, rather than failing with only its name."""
    ids = op.get_bind().execute(sa.text(f"SELECT id FROM posts WHERE NOT ({sql}) ORDER BY id"))
    stranded = ids.scalars().all()
    if stranded:
        raise RuntimeError(
            f"{len(stranded)} post(s) would violate the constraint: "
            f"{stranded[:20]}{' ...' if len(stranded) > 20 else ''}"
        )


def upgrade() -> None:
    op.drop_constraint(OLD_CHECK, "posts", type_="check")
    op.execute("UPDATE posts SET href = NULL WHERE kind = 'aggregate'")
    _stranded(NEW_SQL)
    op.create_check_constraint(NEW_CHECK, "posts", NEW_SQL)
    op.execute(
        f"""
        UPDATE source_items
           SET extracted_text = replace(extracted_text, E'\\n', E'\\n\\n')
         WHERE source_id IN ({EXTRACTING})
           AND strpos(extracted_text, E'\\n') > 0
           AND strpos(extracted_text, E'\\n\\n') = 0
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        UPDATE source_items
           SET extracted_text = regexp_replace(extracted_text, E'\\n\\n+', E'\\n', 'g')
         WHERE source_id IN ({EXTRACTING})
        """
    )
    op.drop_constraint(NEW_CHECK, "posts", type_="check")
    op.execute(
        """
        UPDATE posts p
           SET href = (
                 SELECT si.url
                   FROM source_items si
                  WHERE si.story_id = p.story_id
                  ORDER BY si.published_at ASC NULLS LAST, si.id ASC
                  LIMIT 1
               )
         WHERE p.kind = 'aggregate'
        """
    )
    _stranded(OLD_SQL)
    op.create_check_constraint(OLD_CHECK, "posts", OLD_SQL)
