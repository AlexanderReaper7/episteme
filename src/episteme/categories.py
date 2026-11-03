"""The feed's categories: a fixed two-level list, Google News' sections (0066).

Navigation, not preference. Topics (0018) are the free vocabulary the profile
learns against; a category is where a story is filed, one leaf per story, chosen
by triage from an enum the grammar enforces (0027). A leaf is a section's own
slug ("health") or a sub-section's ("technology/ai"); a story that belongs to a
section but to none of its sub-sections is filed under the section itself, the
way Google News' "Latest" holds a section's whole stream.

The list is code rather than rows: the triage schema is built from it at import,
and a category nobody can file into is not navigation. Changing it is a commit,
and a leaf that disappears leaves its stories filed under a slug `label` reads
as its own words until they are re-categorized.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Section:
    slug: str
    label: str
    #: (slug, label) per sub-section; the full leaf slug is `section/slug`.
    subs: tuple[tuple[str, str], ...] = ()


SECTIONS: tuple[Section, ...] = (
    Section("sweden", "Sweden"),
    Section("world", "World"),
    Section(
        "business",
        "Business",
        (("economy", "Economy"), ("markets", "Markets"), ("companies", "Companies")),
    ),
    Section(
        "technology",
        "Technology",
        (
            ("ai", "AI"),
            ("hardware", "Hardware"),
            ("software", "Software"),
            ("internet", "Internet"),
        ),
    ),
    Section(
        "science",
        "Science",
        (
            ("space", "Space"),
            ("physics", "Physics"),
            ("biology", "Biology"),
            ("environment", "Environment"),
        ),
    ),
    Section("health", "Health"),
    Section(
        "entertainment",
        "Entertainment",
        (("games", "Games"), ("film-tv", "Film & TV"), ("music", "Music")),
    ),
    Section("sports", "Sports"),
)

_BY_SLUG = {section.slug: section for section in SECTIONS}

#: Every slug a story may be filed under, sections first in nav order, each
#: followed by its sub-sections. The triage enum is this tuple.
LEAVES: tuple[str, ...] = tuple(
    slug
    for section in SECTIONS
    for slug in (section.slug, *(f"{section.slug}/{sub}" for sub, _ in section.subs))
)


def section_of(leaf: str) -> str:
    return leaf.split("/", 1)[0]


def label(leaf: str) -> str:
    """A sub-section reads "Technology › AI", a section "Health", and a slug no
    longer in the list reads as its own words."""
    section = _BY_SLUG.get(section_of(leaf))
    if section is None:
        return leaf.replace("-", " ").replace("/", " › ")
    if "/" not in leaf:
        return section.label
    sub = leaf.split("/", 1)[1]
    sub_label = dict(section.subs).get(sub, sub.replace("-", " "))
    return f"{section.label} › {sub_label}"


def short_label(leaf: str) -> str:
    """The leaf's own name: "AI", not "Technology › AI"."""
    return label(leaf).rsplit(" › ", 1)[-1]


def is_leaf(slug: str) -> bool:
    return slug in LEAVES


def prompt_list() -> str:
    """The list as a model reads it: one line per section, sub-sections after."""
    lines = []
    for section in SECTIONS:
        line = f"- {section.slug}: {section.label}"
        if section.subs:
            line += (
                " (or "
                + ", ".join(f"{section.slug}/{s} for {lbl}" for s, lbl in section.subs)
                + ")"
            )
        lines.append(line)
    return "\n".join(lines)


def as_json() -> list[dict]:
    """The list for a client: `/api/categories`."""
    return [
        {
            "slug": section.slug,
            "label": section.label,
            "subs": [{"slug": f"{section.slug}/{s}", "label": lbl} for s, lbl in section.subs],
        }
        for section in SECTIONS
    ]
