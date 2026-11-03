"""The reader's editorial rules, as the models are shown them (0066).

Rows in `editorial_rules`, edited on /tune. Triage and the check read the same
numbered list, and the number IS the row's id, so a check that names the rule a
story broke names a row rather than a position that moves when a rule above it
is deleted.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import EditorialRule


class RuleError(Exception):
    """A rule that must not be stored, in words the panel can show."""


#: Long enough for a rule with an example in it, short enough that eight of them
#: stay a list rather than a prompt of their own.
MAX_RULE_CHARS = 300


async def enabled(session: AsyncSession) -> list[EditorialRule]:
    return list(
        (
            await session.execute(
                select(EditorialRule).where(EditorialRule.enabled).order_by(EditorialRule.id)
            )
        ).scalars()
    )


async def every(session: AsyncSession) -> list[EditorialRule]:
    return list((await session.execute(select(EditorialRule).order_by(EditorialRule.id))).scalars())


def numbered(rules: list[EditorialRule]) -> str:
    """One line per rule, `[id] text`. A reader with no rules gets a sentence
    saying so, because an empty slot reads as a paragraph that was lost."""
    if not rules:
        return "(The reader has set no rules.)"
    return "\n".join(f"[{rule.id}] {rule.text}" for rule in rules)


def clean(text: str) -> str:
    """The text a rule is stored with, or RuleError."""
    text = " ".join((text or "").split())
    if not text:
        raise RuleError("Write the rule first")
    if len(text) > MAX_RULE_CHARS:
        raise RuleError(f"A rule is at most {MAX_RULE_CHARS} characters; this is {len(text)}")
    return text


async def add(session: AsyncSession, text: str) -> EditorialRule:
    rule = EditorialRule(text=clean(text))
    session.add(rule)
    await session.commit()
    return rule


async def _get(session: AsyncSession, rule_id: int) -> EditorialRule:
    rule = await session.get(EditorialRule, rule_id)
    if rule is None:
        raise RuleError(f"No rule {rule_id}")
    return rule


async def edit(
    session: AsyncSession, rule_id: int, *, text: str | None = None, enabled: bool | None = None
) -> EditorialRule:
    rule = await _get(session, rule_id)
    if text is not None:
        rule.text = clean(text)
    if enabled is not None:
        rule.enabled = enabled
    await session.commit()
    return rule


async def delete(session: AsyncSession, rule_id: int) -> None:
    """Deleting keeps every story: `stories.broken_rule_id` is SET NULL. Disabling
    is the way to retire a rule and keep the record of what it dropped."""
    await session.delete(await _get(session, rule_id))
    await session.commit()
