"""categories, the fact check and editorial rules

The rest of 0066's schema, after db3edfdb2376 made aggregates render inside
Episteme:

1. `editorial_rules`: the reader's plain-language rules, edited on /tune and
   handed to triage and the check, with its first eight rows inserted here: the
   skip list triage carried since 0063, which the reader chose then, plus
   clickbait and low-effort posts, which the reader named when asking for crap to
   be filtered out. Here rather than in `seeds.py`, because a seed fires into an
   empty table and a reader who deleted every rule would get them back on the
   next deploy.
2. `stories.category`: one leaf of `categories.LEAVES`, nullable and indexed,
   because the feed filters on it. Every existing row starts NULL; the
   `categorize` stage files the stories that are already in the feed.
3. `stories.check_verdict`, `check_note`, `check_evidence`, `checked_at`: the
   fact check. `stories.broken_rule_id`: the rule triage's skip or the check's
   rejection named, SET NULL on the rule's deletion, so deleting a rule never
   deletes a story.
4. Data. Every story with a published article or aggregate post is marked
   `predates`, checked_at now: it was published before the check existed, the
   feed keeps showing it without a verdict, and it is checked like any other the
   moment its cluster grows past `checked_at`. Without this the feed's new gate
   would empty it at once and nothing would refill it until a night of checks.
5. Data. The 801 stories waiting in the write queue go back to `new`, so triage
   judges them again under 0066's bar, where an article covers a whole topic or
   a major event. Their old verdict was "be generous". None has a published
   post (measured below), so nothing visible changes until triage runs.

Reviewed 2026-11-03, whole file read. Hand-written from `new --empty`, no
autogenerate involved: this checkout's tooling has no `.env`, so a diff would
have been taken against whatever answers on localhost:5432. Measured against
the live database before writing it, at revision db3edfdb2376's parent
45408ef45125 plus the rehearsal of db3edfdb2376: stories by status, aggregated
1207 (all with a published post), written 448 (all), filed 35 (all), skipped 85
(none), triaged 801 (none, all origin `ingest`). So step 4 marks 1655 rows and
step 5 moves 801. No column is renamed or retyped.

The downgrade drops what the upgrade added and puts the write queue back at
`triaged`, identified as `new` stories that carry a `write` decision, which is
exactly the set step 5 moved as long as triage has not run in between.

Revision ID: 081292cf2b80
Revises: db3edfdb2376
Create Date: 2026-11-03 13:02:11.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "081292cf2b80"
down_revision = "db3edfdb2376"
branch_labels = None
depends_on = None


#: Literal rather than imported: a migration must apply the same rows whatever
#: the application code says later.
FIRST_RULES = (
    "No rage-bait, outrage or engagement bait.",
    "No drama or personal conflict between people.",
    "No celebrity news or gossip.",
    "No isolated crimes or accidents without wider significance.",
    "No advertising, deals, discounts or sponsored content.",
    "No pure speculation: a rumour needs concrete specifications or a credible source.",
    "No clickbait: a headline that withholds what happened, or promises more than the story holds.",
    "No low-effort posts: memes, jokes, screenshots without context, or questions asking for help.",
)


def upgrade() -> None:
    rules = op.create_table(
        "editorial_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.bulk_insert(rules, [{"text": text} for text in FIRST_RULES])
    op.add_column("stories", sa.Column("category", sa.String(length=40), nullable=True))
    op.create_index("ix_stories_category", "stories", ["category"])
    op.add_column("stories", sa.Column("check_verdict", sa.String(length=20), nullable=True))
    op.add_column("stories", sa.Column("check_note", sa.Text(), nullable=True))
    op.add_column(
        "stories",
        sa.Column(
            "check_evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column("stories", sa.Column("broken_rule_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "stories_broken_rule_id_fkey",
        "stories",
        "editorial_rules",
        ["broken_rule_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("stories", sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        UPDATE stories s
           SET check_verdict = 'predates', checked_at = now()
         WHERE EXISTS (
                 SELECT 1 FROM posts p
                  WHERE p.story_id = s.id
                    AND p.status = 'published'
                    AND p.kind IN ('article', 'aggregate')
               )
        """
    )
    op.execute(
        """
        UPDATE stories s
           SET status = 'new'
         WHERE s.status = 'triaged'
           AND NOT EXISTS (
                 SELECT 1 FROM posts p WHERE p.story_id = s.id AND p.status = 'published'
               )
        """
    )


def downgrade() -> None:
    op.execute(
        "UPDATE stories SET status = 'triaged' WHERE status = 'new' AND triage_decision = 'write'"
    )
    op.drop_column("stories", "checked_at")
    op.drop_constraint("stories_broken_rule_id_fkey", "stories", type_="foreignkey")
    op.drop_column("stories", "broken_rule_id")
    op.drop_column("stories", "check_evidence")
    op.drop_column("stories", "check_note")
    op.drop_column("stories", "check_verdict")
    op.drop_index("ix_stories_category", table_name="stories")
    op.drop_column("stories", "category")
    op.drop_table("editorial_rules")
