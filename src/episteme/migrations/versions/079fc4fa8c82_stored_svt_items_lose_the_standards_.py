"""stored SVT items lose the standards blurb

Extraction now cuts a page's text at the line that opens its site's boilerplate
(`ingest/page.py:strip_boilerplate`, 0066), and this applies the same cut to the
SVT items stored before it: the line "Så arbetar vi" or "Så arbetar vi på SVT
Verifierar", as a heading or a plain line, and everything after it. Rows are
chosen by their URL's host, as the code chooses them.

Measured against the live database before writing it, at revision 081292cf2b80:
326 items from the four SVT sources, 321 of them at svt.se and five at svtplay.se.
314 hold the blurb, all at svt.se: 312 the standards blurb (one as a `#` heading,
from after extraction stored markdown) and two SVT Verifierar's. 258 end with it.
The other 56 go on into SVT's topic boxes ("Val 2026", "Stormen Boelo", "SVT
Verifierar"), lists of links to other SVT articles. No item outside svt.se holds
the phrase. The SQL below was run on that database in a rolled-back transaction:
it changed 314 rows, cut 258 to 724 characters from each, 101157 in all, and gave
the same text as `strip_boilerplate` for all 321 svt.se rows. The shortest results,
106 characters, are SVT Väst's daily "Nyheter från dagen" live blogs, whose
stored text was only the intro before the cut too.

Embeddings are not recomputed. The blurb is the same paragraph at the end of 312
items, so it drew their vectors slightly towards each other; the stories they were
clustered into stay as they are, and items ingested from now on are embedded
without it.

The downgrade does nothing: the cut text is the boilerplate itself, and the
pg_dump the migrate container takes before upgrading holds it (0015).

Reviewed 2026-11-03, whole file read. Hand-written from `new --empty`, no
autogenerate involved.

Revision ID: 079fc4fa8c82
Revises: 081292cf2b80
Create Date: 2026-11-03 14:22:14.938086
"""

from alembic import op

revision = "079fc4fa8c82"
down_revision = "081292cf2b80"
branch_labels = None
depends_on = None

# PostgreSQL's default regex mode: `^` and `$` are the ends of the string and `.`
# matches a newline, so the line has to start the text or follow a newline, end
# it or precede one, and `.*` takes the rest.
SVT_HOST = r"^https?://([^/?#:]*\.)?svt\.se([/?#:]|$)"
BLURB = r"(^|\n)(#+ )?Så arbetar vi( på SVT Verifierar)?(\n.*)?$"


def upgrade() -> None:
    op.execute(
        f"""
        UPDATE source_items
           SET extracted_text = rtrim(regexp_replace(extracted_text, '{BLURB}', ''), E' \\t\\r\\n')
         WHERE url ~ '{SVT_HOST}'
           AND extracted_text ~ '{BLURB}'
        """
    )


def downgrade() -> None:
    pass
