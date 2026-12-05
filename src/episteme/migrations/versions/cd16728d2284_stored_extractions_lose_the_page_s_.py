"""stored extractions lose the page's indentation

Extraction now removes each line's leading whitespace outside a ``` fence
(`ingest/page.py:unindent`), and this applies the same rule to the items stored
before it. trafilatura's markdown indents nothing of its own, so what it kept was
the page's HTML indentation: a tab before TechPowerUp's headline and six before
every Phoronix paragraph. Markdown reads a line indented by a tab or four spaces
as code, and the app's reader showed those lines as code blocks.

Only `rss` and `listing` rows, the adapters that extract through `extract_page`.
A Reddit item's text holds the post's own markdown, where an indented block can
be code someone meant, and its linked page is cleaned on the next ingest.

Measured against the live database before writing it, at revision 079fc4fa8c82:
7565 items with an extraction, 7365 of them rss or listing, and the rule changes
1746 (1742 rss, 4 listing). No Reddit item was stored yet. Of the 24 holding a
fence, the rule leaves every fenced line as it was, and after it no line outside
a fence is indented. The logic is copied here rather than imported, so a later
edit to `unindent` cannot change what this revision did; on that export the copy
and `unindent` gave the same text for all 7365 rows.

Embeddings are not recomputed: the whitespace is not text the embedder weighs.

The downgrade does nothing: the pg_dump the migrate container takes before
upgrading holds the indented text (0015).

Reviewed 2026-12-05, whole file read. Hand-written from `new --empty`, no
autogenerate involved.

Revision ID: cd16728d2284
Revises: 079fc4fa8c82
Create Date: 2026-12-05 14:23:00.617265
"""

import re

import sqlalchemy as sa
from alembic import op

revision = "cd16728d2284"
down_revision = "079fc4fa8c82"
branch_labels = None
depends_on = None

_FENCE = re.compile(r"^\s*```")


def _unindent(text: str) -> str:
    lines = []
    fenced = False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            lines.append(line.lstrip())
        else:
            lines.append(line if fenced else line.lstrip())
    return "\n".join(lines)


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            r"""
            SELECT si.id, si.extracted_text
              FROM source_items si
              JOIN sources s ON s.id = si.source_id
             WHERE s.type_name IN ('rss', 'listing')
               AND si.extracted_text ~ '(^|\n)[ \t]+'
            """
        )
    ).all()
    update = sa.text("UPDATE source_items SET extracted_text = :text WHERE id = :id")
    for id_, text in rows:
        cleaned = _unindent(text)
        if cleaned != text:
            bind.execute(update, {"id": id_, "text": cleaned})


def downgrade() -> None:
    pass
