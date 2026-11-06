"""A handwritten draft is held to the writer's draft rules plus the decisions the
pipeline's other stages would have made (0067). No database: these are the
refusals that happen before `file` touches one."""

import pytest
from pydantic import ValidationError

from episteme.handwritten import HandwrittenArticle

QUIZ = {
    "type": "quiz",
    "questions": [
        {
            "question": "Why did the freezers warm up?",
            "choices": ["A changed setpoint", "A power cut"],
            "answer_index": 0,
            "explanation": "The attackers changed the setpoint; the power stayed on.",
        }
    ],
}


def _draft(**overrides) -> dict:
    draft = {
        "story_id": 1,
        "model": "claude-opus-5-5",
        "category": "technology/internet",
        "reason": "A major event covered by five outlets in two languages.",
        "notes": "Read the five items and the vendor's advisory.",
        "summary": "Thirty Swedish grocery stores lost their frozen stock.",
        "title": "The freezer attacks",
        "difficulty": "intermediate",
        "topics": ["cybersecurity"],
        "sections": [{"type": "prose", "text": "Body."}, QUIZ],
        "further_reading_urls": [],
    }
    draft.update(overrides)
    return draft


def test_a_complete_draft_is_accepted():
    assert HandwrittenArticle.model_validate(_draft()).category == "technology/internet"


def test_a_draft_without_a_quiz_is_refused_as_the_writers_is():
    with pytest.raises(ValidationError, match="quiz"):
        HandwrittenArticle.model_validate(_draft(sections=[{"type": "prose", "text": "Body."}]))


def test_a_category_outside_the_fixed_list_is_refused():
    with pytest.raises(ValidationError, match="not a category"):
        HandwrittenArticle.model_validate(_draft(category="technology/security"))


def test_a_card_that_ends_mid_sentence_is_refused():
    with pytest.raises(ValidationError, match="mid-sentence"):
        HandwrittenArticle.model_validate(_draft(summary="Thirty stores lost their"))


def test_the_author_is_required():
    draft = _draft()
    del draft["model"]
    with pytest.raises(ValidationError, match="model"):
        HandwrittenArticle.model_validate(draft)
