"""The fact check, the reader's rules and the categories (0066).

The check decides what reaches the feed: a story it keeps gets its card, one it
drops loses whatever it had published. These tests hold that contract, the
evidence rule it shares with the writer's further reading (0007), and the two
lists triage is handed with every story.
"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from episteme import categories, rules
from episteme.llm import agent
from episteme.llm.harness import fill
from episteme.llm.prompts import CATEGORIZE_SYSTEM, CHECK_SYSTEM, TRIAGE_SYSTEM
from episteme.llm.schemas import CheckResult, TriageResult
from episteme.models import CHECK_KEPT, CHECK_VERDICTS, POST_KINDS, Story
from episteme.recommend.profile import ProfileState
from episteme.worker import check, pending, pipeline


def _sql(clause) -> str:
    return str(clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


# --- the categories ---------------------------------------------------------------


def test_the_leaves_are_every_section_then_its_subsections_in_nav_order():
    assert categories.LEAVES[:3] == ("sweden", "world", "business")
    assert categories.LEAVES[3:6] == ("business/economy", "business/markets", "business/companies")
    assert "technology/ai" in categories.LEAVES and "entertainment/film-tv" in categories.LEAVES
    assert len(categories.LEAVES) == len(set(categories.LEAVES))


@pytest.mark.parametrize(
    ("leaf", "label"),
    [
        ("technology/ai", "Technology › AI"),
        ("health", "Health"),
        ("entertainment/film-tv", "Entertainment › Film & TV"),
        # A leaf that left the list reads as its own words until re-filed.
        ("culture/books", "culture › books"),
    ],
)
def test_a_leaf_reads_as_its_section_and_sub_section(leaf, label):
    assert categories.label(leaf) == label


def test_the_triage_enum_is_the_leaf_list():
    """The grammar is what keeps a model from inventing a section (0027)."""
    enum = TriageResult.model_json_schema()["properties"]["category"]["enum"]
    assert tuple(enum) == categories.LEAVES


def test_every_leaf_is_named_in_the_prompt_list():
    listed = categories.prompt_list()
    for leaf in categories.LEAVES:
        assert leaf in listed, leaf


def test_the_api_list_carries_full_leaf_slugs():
    tech = next(s for s in categories.as_json() if s["slug"] == "technology")
    assert {"slug": "technology/ai", "label": "AI"} in tech["subs"]


# --- the reader's rules ----------------------------------------------------------


def test_a_rule_is_stored_as_one_line_of_words():
    assert rules.clean("  No   rage-bait.\n\nEver. ") == "No rage-bait. Ever."


@pytest.mark.parametrize("text", ["", "   \n", "x" * (rules.MAX_RULE_CHARS + 1)])
def test_an_empty_or_overlong_rule_is_refused_in_words(text):
    with pytest.raises(rules.RuleError):
        rules.clean(text)


def test_rules_are_numbered_by_row_id_so_a_deletion_never_renumbers():
    listed = rules.numbered([SimpleNamespace(id=3, text="A"), SimpleNamespace(id=9, text="B")])
    assert listed == "[3] A\n[9] B"


def test_no_rules_is_said_rather_than_left_as_a_hole():
    assert rules.numbered([]) == "(The reader has set no rules.)"


@pytest.mark.parametrize(
    ("template", "slots"),
    [
        (TRIAGE_SYSTEM, {"rules": "[1] r", "categories": "c"}),
        (CATEGORIZE_SYSTEM, {"categories": "c"}),
        (CHECK_SYSTEM, {"rules": "[1] r", "today": "2026-11-03", "language": "Swedish"}),
    ],
)
def test_every_prompt_slot_is_filled(template, slots):
    """`fill` refuses a slot left open, so this fails if a prompt gains one that
    its stage does not fill."""
    filled = fill(template, **slots)
    assert "{{" not in filled


# --- what is due -------------------------------------------------------------------


def test_the_check_takes_what_triage_kept_unchecked_or_grown_since():
    sql = _sql(pending.check_pending(ProfileState()))
    assert "stories.triage_decision IN ('write', 'aggregate')" in sql
    assert "stories.status IN ('triaged', 'aggregated', 'written')" in sql
    assert "stories.checked_at IS NULL" in sql
    assert "stories.checked_at < stories.last_item_at" in sql
    # Only inside the clustering window: an older story takes no new items.
    assert "stories.last_item_at >=" in sql


def test_the_writer_waits_for_a_kept_verdict_unless_the_reader_asked():
    sql = _sql(pending.write_pending(ProfileState()))
    kept = ", ".join(f"'{verdict}'" for verdict in CHECK_KEPT)
    assert f"stories.check_verdict IN ({kept})" in sql
    assert "stories.origin = 'user'" in sql


def test_categorize_takes_only_published_stories_with_no_category():
    sql = _sql(pending.categorize_pending())
    assert "stories.category IS NULL" in sql
    assert "posts.status = 'published'" in sql


def test_kept_and_dropped_partition_the_verdicts():
    dropped = set(CHECK_VERDICTS) - set(CHECK_KEPT)
    assert dropped == {"false", "rejected"}
    # `predates` is the migration's, never the model's.
    assert "predates" not in CheckResult.model_json_schema()["properties"]["verdict"]["enum"]


def test_the_kinds_the_check_judges_are_the_ones_the_editorial_pipeline_makes():
    assert {k for k, spec in POST_KINDS.items() if spec.checked} == {"article", "aggregate"}


# --- the harness -------------------------------------------------------------------


def test_the_check_harness_offers_research_and_ends_on_finish_check():
    harness = check.check_harness(language="Swedish", rules_text="[4] No ads.", today="2026-11-03")
    assert [tool.name for tool in harness.tools] == ["web_search", "fetch_page", "finish_check"]
    assert harness.tool("finish_check").terminal
    assert harness.role == "main"
    assert "[4] No ads." in harness.system
    assert "2026-11-03" in harness.system
    assert "Swedish" in harness.system


def _item(id=1, url="https://ars.example/1", text="Text.", published=datetime(2026, 11, 2)):
    return SimpleNamespace(
        id=id,
        title=f"Item {id}",
        url=url,
        source=SimpleNamespace(name="Ars", language="English"),
        extracted_text=text,
        raw_content=None,
        published_at=published,
        created_at=published,
    )


def test_the_seed_dates_every_item(monkeypatch):
    """Old news presented as new is a verdict, and needs the date to be reached."""
    seed = check.check_seed([_item(), _item(2, "https://b.example/2")])
    assert "Published: 2026-11-02" in seed
    assert seed.index("Item 1") < seed.index("Item 2")


def test_the_seed_stops_at_its_budget(monkeypatch):
    monkeypatch.setattr(check.settings, "max_check_source_chars", 10)
    seed = check.check_seed([_item(text="x" * 50), _item(2, text="never read")])
    assert "never read" not in seed


# --- evidence --------------------------------------------------------------------


def test_evidence_is_what_the_run_fetched_and_the_verdict_cited():
    fetch_log = [
        {"url": "https://agency.example/release", "title": "The release"},
        {"url": "https://other.example/dead-end", "title": "Unrelated"},
        {"url": "https://ars.example/1", "title": "The item itself"},
    ]
    cited = [
        "https://agency.example/release/",  # a trailing slash is the same page
        "https://never-fetched.example/claimed",
        "https://ars.example/1",
    ]
    assert check.evidence(fetch_log, cited, item_urls={"https://ars.example/1"}) == [
        {
            "title": "The release",
            "url": "https://agency.example/release",
            "outlet": "agency.example",
        }
    ]


# --- applying a verdict ------------------------------------------------------------


class _Session:
    def __init__(self):
        self.executed = []

    async def execute(self, statement):
        self.executed.append(statement)
        return SimpleNamespace(rowcount=1)


def _story(**kw):
    fields = dict(
        id=7,
        origin="ingest",
        check_verdict=None,
        check_note=None,
        check_evidence=[],
        broken_rule_id=None,
        checked_at=None,
    )
    fields.update(kw)
    return SimpleNamespace(**fields)


@pytest.fixture
def minted(monkeypatch):
    calls = []

    async def ensure(_session, story):
        calls.append(story.id)

    monkeypatch.setattr(pipeline, "ensure_aggregate_post", ensure)
    return calls


FOUND = {"url": "https://agency.example/release", "title": "The release"}


async def _apply(story, result, session=None, rule_ids=frozenset({3}), fetch_log=(FOUND,)):
    session = session or _Session()
    await check.apply_verdict(
        session,
        story,
        result,
        fetch_log=list(fetch_log),
        item_urls={"https://ars.example/1"},
        rule_ids=set(rule_ids),
    )
    return session


@pytest.mark.parametrize("verdict", ["corroborated", "primary", "unverified", "disputed"])
async def test_a_kept_verdict_mints_the_card_and_archives_nothing(verdict, minted):
    story = _story()
    result = CheckResult(
        note=" Checked. ", evidence_urls=[FOUND["url"]], verdict=verdict, broken_rule=None
    )
    session = await _apply(story, result)
    assert minted == [7]
    assert session.executed == []
    assert story.check_verdict == verdict and story.check_note == "Checked."
    assert story.checked_at is not None


@pytest.mark.parametrize(
    ("cited", "fetched"),
    [
        (["https://ars.example/1"], [{"url": "https://ars.example/1"}]),  # its own outlet
        (["https://agency.example/release"], []),  # cited, never fetched
        ([], [FOUND]),  # fetched, not cited
    ],
)
async def test_a_corroboration_with_no_evidence_is_stored_as_unconfirmed(cited, fetched, minted):
    """Seen live 2026-11-03: search unreachable, and three stories came back
    corroborated by the outlets in their own cluster."""
    story = _story()
    result = CheckResult(
        note="Several outlets report it.",
        evidence_urls=cited,
        verdict="corroborated",
        broken_rule=None,
    )
    await _apply(story, result, fetch_log=fetched)
    assert story.check_verdict == "unverified" and story.check_evidence == []
    assert minted == [7]


@pytest.mark.parametrize("verdict", ["false", "rejected"])
async def test_a_dropped_verdict_archives_what_the_story_published(verdict, minted):
    session = await _apply(_story(), CheckResult(note="n.", verdict=verdict, broken_rule=None))
    assert minted == []
    (statement,) = session.executed
    sql = _sql(statement)
    assert sql.startswith("UPDATE posts SET status='archived'")
    assert "posts.story_id = 7" in sql and "posts.status = 'published'" in sql


async def test_a_reader_request_is_labelled_but_not_dropped(minted):
    story = _story(origin="user")
    session = await _apply(story, CheckResult(note="n.", verdict="false", broken_rule=None))
    assert session.executed == [] and minted == []
    assert story.check_verdict == "false"


@pytest.mark.parametrize(
    ("verdict", "named", "stored"),
    [
        ("rejected", 3, 3),
        ("rejected", 99, None),  # not a rule the prompt listed
        ("disputed", 3, None),  # only a rejection breaks a rule
    ],
)
async def test_a_broken_rule_is_recorded_only_as_a_listed_rule_of_a_rejection(
    verdict, named, stored, minted
):
    story = _story()
    await _apply(story, CheckResult(note="n.", verdict=verdict, broken_rule=named))
    assert story.broken_rule_id == stored


# --- one whole run ----------------------------------------------------------------


class _Gateway:
    """The main model, scripted: one search, finish_check, then the verdict."""

    def __init__(self, verdict: dict):
        self.verdict = verdict
        self.calls = []

    async def chat_messages(self, role, messages, tools=None, response_schema=None, **_kw):
        self.calls.append({"role": role, "tools": tools, "schema": response_schema})
        if response_schema is not None:
            return {"role": "assistant", "content": json.dumps(self.verdict)}
        turn = len([c for c in self.calls if c["schema"] is None])
        name = "web_search" if turn == 1 else "finish_check"
        args = {"query": "chip ships"} if turn == 1 else {"note": "settled"}
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": f"c{turn}", "function": {"name": name, "arguments": json.dumps(args)}}
            ],
        }


async def test_a_run_researches_then_closes_on_a_validated_verdict(monkeypatch, minted):
    gateway = _Gateway(
        {
            "note": "The vendor's own release confirms it.",
            "evidence_urls": [],
            "verdict": "primary",
            "broken_rule": None,
        }
    )
    monkeypatch.setattr(agent, "gateway", gateway)

    async def search(_query):
        return [{"title": "Release", "url": "https://vendor.example/r", "snippet": "s"}]

    monkeypatch.setattr("episteme.research.web_search", search)

    async def items(_session, _story):
        return [_item()]

    monkeypatch.setattr(pipeline, "_story_items", items)
    story = _story()
    assert await check._check_story(_Session(), story, "[3] No ads.", {3}) is True
    assert story.check_verdict == "primary"
    assert minted == [7]
    assert all(call["role"] == "main" for call in gateway.calls)
    # The verdict turn is grammar-constrained by the schema, not by trust.
    assert gateway.calls[-1]["schema"] == CheckResult.model_json_schema()


async def test_an_unparsable_verdict_leaves_the_story_unchecked(monkeypatch, minted):
    """Unchecked rather than guessed: the next run picks it up again."""

    class _Broken(_Gateway):
        async def chat_messages(self, role, messages, tools=None, response_schema=None, **kw):
            if response_schema is not None:
                self.calls.append({"role": role, "tools": tools, "schema": response_schema})
                return {"role": "assistant", "content": "not json"}
            return {"role": "assistant", "content": "I am done."}

    monkeypatch.setattr(agent, "gateway", _Broken({}))

    async def items(_session, _story):
        return [_item()]

    monkeypatch.setattr(pipeline, "_story_items", items)
    story = _story()
    assert await check._check_story(_Session(), story, "", set()) is False
    assert story.check_verdict is None and story.checked_at is None
    assert minted == []


async def test_a_note_cut_off_mid_sentence_is_sent_back_and_the_finished_one_stored(
    monkeypatch, minted
):
    """MEASURED 2026-11-03: at `max_length=400` all three notes of a live dry run
    came back exactly 400 characters long, cut mid-word, because llama.cpp
    compiles the cap into the grammar. The cap is a runaway guard now, and a note
    that does not finish goes back through the repair retry."""

    class _Cut(_Gateway):
        answers = [
            "Police say the stolen watch was found with a serial number matching the stolen ",
            "Police say the watch was found with a matching serial number.",
        ]

        async def chat_messages(self, role, messages, tools=None, response_schema=None, **kw):
            if response_schema is None:
                return await super().chat_messages(role, messages, tools, None, **kw)
            self.calls.append({"role": role, "tools": tools, "schema": response_schema})
            note = self.answers.pop(0)
            return {
                "role": "assistant",
                "content": json.dumps(
                    {"note": note, "evidence_urls": [], "verdict": "primary", "broken_rule": None}
                ),
            }

    monkeypatch.setattr(agent, "gateway", _Cut({}))

    async def search(_query):
        return []

    monkeypatch.setattr("episteme.research.web_search", search)

    async def items(_session, _story):
        return [_item()]

    monkeypatch.setattr(pipeline, "_story_items", items)
    story = _story()
    assert await check._check_story(_Session(), story, "", set()) is True
    assert story.check_note == "Police say the watch was found with a matching serial number."


@pytest.mark.parametrize("note", ["", "  ", "BBC reports the attack and the same death"])
def test_a_note_that_does_not_finish_is_not_a_verdict(note):
    with pytest.raises(ValidationError):
        CheckResult(note=note, verdict="corroborated", broken_rule=None)


def test_a_note_may_end_on_a_swedish_closing_quote():
    assert CheckResult(note="Polisen skriver »gripen«.", verdict="primary", broken_rule=None).note
    assert CheckResult(
        note="Polisen bekräftar ”gripandet”", verdict="primary", broken_rule=None
    ).note


# --- triage under the rules ------------------------------------------------------


class _TriageSession:
    def __init__(self, story):
        self.story = story
        self.commits = 0

    async def execute(self, _query):
        story = self.story
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [story]))

    async def commit(self):
        self.commits += 1


async def _triage(monkeypatch, story, result: TriageResult, enabled_rules=()):
    seen = {}

    class _Fast:
        async def complete_json(self, role, system, prompt, schema):
            seen["system"] = system
            return result

    async def nothing(*_a, **_kw):
        return None

    async def labels(*_a, **_kw):
        return {}

    async def enabled(_session):
        return list(enabled_rules)

    async def resolve(_session, raw, **_kw):
        return list(raw)

    async def items(_session, _story):
        return [_item()]

    async def no_pause(_session):
        return False

    retired, minted = [], []

    async def retire(_session, story_id):
        retired.append(story_id)

    async def ensure(_session, s):
        minted.append(s.id)

    monkeypatch.setattr(pipeline, "gateway", _Fast())
    monkeypatch.setattr(pipeline.profile, "load", nothing)
    monkeypatch.setattr(pipeline.profile, "describe", lambda *_a, **_kw: "")
    monkeypatch.setattr(pipeline.topics, "slug_labels", labels)
    monkeypatch.setattr(pipeline.topics, "resolve", resolve)
    monkeypatch.setattr(pipeline.rules, "enabled", enabled)
    monkeypatch.setattr(pipeline, "_story_items", items)
    monkeypatch.setattr(pipeline, "pause_requested", no_pause)
    monkeypatch.setattr(pipeline, "_retire_aggregate_post", retire)
    monkeypatch.setattr(pipeline, "ensure_aggregate_post", ensure)
    assert await pipeline.triage_stories(_TriageSession(story), story_id=story.id) == 1
    return seen["system"], retired, minted


def _triage_story(**kw):
    fields = dict(
        id=5,
        status="new",
        check_verdict=None,
        checked_at=None,
        last_item_at=datetime.now(UTC),
        category=None,
        broken_rule_id=None,
    )
    fields.update(kw)
    return SimpleNamespace(**fields)


def _result(**kw):
    fields = dict(
        decision="aggregate",
        quality_score=6,
        topics=["chips"],
        category="technology/hardware",
        broken_rule=None,
        reason="r",
    )
    fields.update(kw)
    return TriageResult(**fields)


async def test_triage_is_shown_the_rules_by_id_and_the_categories(monkeypatch):
    system, _, _ = await _triage(
        monkeypatch,
        _triage_story(),
        _result(),
        enabled_rules=[SimpleNamespace(id=4, text="No crypto.")],
    )
    assert "[4] No crypto." in system
    assert "technology/hardware" in system
    assert "{{" not in system


async def test_triage_files_the_story_and_leaves_the_card_to_the_check(monkeypatch):
    story = _triage_story()
    _, retired, minted = await _triage(monkeypatch, story, _result())
    assert story.category == "technology/hardware"
    assert story.status == "aggregated"
    assert minted == [] and retired == []


async def test_a_retriaged_story_under_a_verdict_that_still_holds_gets_its_card(monkeypatch):
    now = datetime.now(UTC)
    story = _triage_story(
        check_verdict="corroborated", checked_at=now, last_item_at=now - timedelta(hours=1)
    )
    _, _, minted = await _triage(monkeypatch, story, _result())
    assert minted == [5]


async def test_a_skip_names_a_listed_rule_and_retires_the_card(monkeypatch):
    story = _triage_story()
    _, retired, _ = await _triage(
        monkeypatch,
        story,
        _result(decision="skip", broken_rule=4),
        enabled_rules=[SimpleNamespace(id=4, text="No crypto.")],
    )
    assert story.broken_rule_id == 4 and retired == [5]


async def test_a_rule_number_the_prompt_never_showed_is_not_recorded(monkeypatch):
    story = _triage_story()
    await _triage(monkeypatch, story, _result(decision="skip", broken_rule=12))
    assert story.broken_rule_id is None


def test_the_stage_names_its_story_columns():
    """The model columns the stages write exist on the model."""
    for column in ("category", "check_verdict", "check_note", "check_evidence", "broken_rule_id"):
        assert column in Story.__table__.columns
