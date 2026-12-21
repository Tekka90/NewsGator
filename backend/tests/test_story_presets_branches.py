"""Characterization tests pinning validation/evaluation branches of story_presets."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.services import story_presets as sp

NOW = datetime(2026, 10, 21, 12, tzinfo=UTC)
AGE_MSG = "criteria.max_age_days must be an integer 1-3650"
CAT_MSG = "invalid entry in criteria.category_ids"
SORT_MSG = "sort must be one of published, updated, sources, saved_at"
BUILTIN_MSG = "builtin kind requires a builtin id (and only builtins use them)"
ICON_MSG = "icon must be a catalog key or a single emoji"
DISPLAY_MSG = "display must be one of icon+label, icon, label"


def _criteria_error(raw: Any) -> tuple[str, str]:
    with pytest.raises(sp.PresetValidationError) as exc:
        sp._validate_criteria(raw)
    return exc.value.code, exc.value.message


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ([], ("invalid_payload", "criteria must be an object")),
        ({"zzz": 1, "aaa": 2}, ("invalid_payload", "unknown criteria field: aaa")),
        ({"status": "nope"}, ("invalid_enum", "criteria.status must be any|unread|updated|saved")),
        ({"feed_ids": "x"}, ("invalid_payload", "criteria.feed_ids must be a list")),
        ({"feed_ids": [True]}, ("invalid_payload", "invalid entry in criteria.feed_ids")),
        ({"category_ids": [""]}, ("invalid_payload", CAT_MSG)),
        ({"category_ids": ["x" * 129]}, ("invalid_payload", CAT_MSG)),
        ({"source_kinds": ["youtube"]}, ("invalid_enum", "invalid entry in criteria.source_kinds")),
        (
            {"feed_ids": list(range(sp.MAX_LIST + 1))},
            ("list_too_large", f"criteria.feed_ids holds at most {sp.MAX_LIST} entries"),
        ),
        ({"query": 3}, ("invalid_payload", "criteria.query must be a string or null")),
        (
            {"query": "x" * (sp.MAX_QUERY + 1)},
            ("query_too_long", f"criteria.query holds at most {sp.MAX_QUERY} characters"),
        ),
        ({"max_age_days": True}, ("invalid_max_age", AGE_MSG)),
        ({"max_age_days": 0}, ("invalid_max_age", AGE_MSG)),
        ({"max_age_days": 3651}, ("invalid_max_age", AGE_MSG)),
        ({"followed_only": 1}, ("invalid_payload", "criteria.followed_only must be a boolean")),
        ({"hidden_only": "yes"}, ("invalid_payload", "criteria.hidden_only must be a boolean")),
        # first failing rule wins
        (
            {"status": "bad", "feed_ids": "x", "hidden_only": 1},
            ("invalid_enum", "criteria.status must be any|unread|updated|saved"),
        ),
        (
            {"feed_ids": "x", "query": 3, "hidden_only": 1},
            ("invalid_payload", "criteria.feed_ids must be a list"),
        ),
        (
            {"query": 3, "max_age_days": 0, "followed_only": 1},
            ("invalid_payload", "criteria.query must be a string or null"),
        ),
        (
            {"max_age_days": 0, "followed_only": 1},
            ("invalid_max_age", AGE_MSG),
        ),
        (
            {"followed_only": 1, "hidden_only": 1},
            ("invalid_payload", "criteria.followed_only must be a boolean"),
        ),
    ],
)
def test_criteria_errors(raw: Any, expected: tuple[str, str]) -> None:
    assert _criteria_error(raw) == expected


def test_criteria_normalisation() -> None:
    out = sp._validate_criteria(
        {
            "status": "saved",
            "feed_ids": [3, 1, 3],
            "category_ids": ["a", "a", "b"],
            "source_kinds": ["rss", "rss", "video"],
            "query": "  hi  ",
            "max_age_days": 7,
            "followed_only": True,
            "hidden_only": True,
        }
    )
    assert out == {
        "status": "saved",
        "feed_ids": [3, 1],
        "category_ids": ["a", "b"],
        "source_kinds": ["rss", "video"],
        "query": "hi",
        "max_age_days": 7,
        "followed_only": True,
        "hidden_only": True,
    }
    assert sp._validate_criteria({"query": "   ", "feed_ids": None})["query"] is None
    assert sp._validate_criteria({})["feed_ids"] == []


def _preset(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "c1", "kind": "custom", "label": "Mine", "icon": "star", "display": "icon+label",
        "enabled": True, "position": 4, "sort": "published", "order": "desc",
        "show_count": True, "criteria": sp.empty_criteria(),
    }
    return {**base, **kw}


def _preset_error(raw: Any) -> tuple[str, str]:
    with pytest.raises(sp.PresetValidationError) as exc:
        sp._validate_preset(raw, 0)
    return exc.value.code, exc.value.message


def _without(key: str) -> dict[str, Any]:
    p = _preset()
    del p[key]
    return p


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("x", ("invalid_payload", "each preset must be an object")),
        (_preset(b=1, a=2), ("invalid_payload", "unknown preset field: a")),
        (_without("icon"), ("invalid_payload", "missing preset field: icon")),
        (_preset(kind="other"), ("invalid_enum", "kind must be builtin|custom")),
        (_preset(id=5), ("invalid_id", "id must be 1-64 characters of [A-Za-z0-9_-]")),
        (_preset(id=""), ("invalid_id", "id must be 1-64 characters of [A-Za-z0-9_-]")),
        (_preset(id="x" * 65), ("invalid_id", "id must be 1-64 characters of [A-Za-z0-9_-]")),
        (_preset(id="a b"), ("invalid_id", "id must be 1-64 characters of [A-Za-z0-9_-]")),
        (
            _preset(id="all"),
            ("invalid_id", BUILTIN_MSG),
        ),
        (
            _preset(kind="builtin", id="mine"),
            ("invalid_id", BUILTIN_MSG),
        ),
        (_preset(label=3), ("invalid_label", "label must be a string or null")),
        (
            _preset(label="x" * (sp.MAX_LABEL + 1)),
            ("invalid_label", f"label holds at most {sp.MAX_LABEL} characters"),
        ),
        (_preset(label="  "), ("invalid_label", "custom presets need a label of 1-40 characters")),
        (_preset(label=None), ("invalid_label", "custom presets need a label of 1-40 characters")),
        (_preset(icon="nope"), ("invalid_icon", ICON_MSG)),
        (_preset(icon=3), ("invalid_icon", ICON_MSG)),
        (_preset(display="x"), ("invalid_enum", DISPLAY_MSG)),
        (_preset(sort="x"), ("invalid_enum", SORT_MSG)),
        (_preset(order="x"), ("invalid_enum", "order must be one of asc, desc")),
        (_preset(enabled=1), ("invalid_payload", "enabled must be a boolean")),
        (_preset(show_count="y"), ("invalid_payload", "show_count must be a boolean")),
        (_preset(position="1"), ("invalid_payload", "position must be an integer")),
        (_preset(criteria="x"), ("invalid_payload", "criteria must be an object")),
        (
            _preset(kind="builtin", id="all", label=None, icon="list",
                    criteria={**sp.empty_criteria(), "status": "unread"}),
            ("builtin_criteria_locked", "built-in presets have fixed criteria"),
        ),
        # first failing rule wins
        (_preset(kind="other", id=5), ("invalid_enum", "kind must be builtin|custom")),
        (_preset(id="all", label=3), ("invalid_id", BUILTIN_MSG)),
        (_preset(label=3, icon="nope"), ("invalid_label", "label must be a string or null")),
        (_preset(icon="nope", display="x"), ("invalid_icon", ICON_MSG)),
        (_preset(display="x", enabled=1), ("invalid_enum", DISPLAY_MSG)),
        (_preset(enabled=1, position="x"), ("invalid_payload", "enabled must be a boolean")),
        (_preset(position="x", criteria="x"), ("invalid_payload", "position must be an integer")),
    ],
)
def test_preset_errors(raw: Any, expected: tuple[str, str]) -> None:
    assert _preset_error(raw) == expected


def test_preset_normalisation() -> None:
    out = sp._validate_preset(_preset(label="  Mine "), 0)
    assert out["label"] == "Mine"
    assert out["position"] == 4
    raw = _preset()
    del raw["position"]
    assert sp._validate_preset(raw, 9)["position"] == 9
    followed = sp.default_preset("followed")
    followed["criteria"] = {k: v for k, v in followed["criteria"].items() if k != "followed_only"}
    assert sp._validate_preset(followed, 0)["criteria"]["followed_only"] is True
    builtin = sp.default_preset("all")
    assert sp._validate_preset(builtin, 0)["label"] is None


def _story(**kw: Any) -> sp.EvalStory:
    base: dict[str, Any] = {
        "id": 1, "title": "Title", "summary": "Sum", "category": "tech", "version": 2,
        "last_updated_at": NOW - timedelta(days=2),
        "article_feed_ids": (1, 2), "article_published": (None, None),
        "article_is_video": (False, True),
    }
    return sp.EvalStory(**{**base, **kw})


@pytest.mark.parametrize(
    ("story_kw", "criteria", "expected"),
    [
        ({}, {}, True),
        ({"is_read": True}, {"status": "unread"}, False),
        ({"is_read": False}, {"status": "unread"}, True),
        ({"is_read": False}, {"status": "updated"}, False),
        ({"is_read": True, "read_at_version": 2}, {"status": "updated"}, False),
        ({"is_read": True, "read_at_version": 1}, {"status": "updated"}, True),
        ({}, {"status": "saved"}, False),
        ({"saved_at": NOW}, {"status": "saved"}, True),
        ({}, {"followed_only": True}, False),
        ({"followed": True}, {"followed_only": True}, True),
        ({}, {"hidden_only": True}, False),
        ({"ignored": True}, {"hidden_only": True}, True),
        ({"ignored": True}, {}, False),
        ({}, {"feed_ids": [9]}, False),
        ({}, {"feed_ids": [2, 9]}, True),
        ({}, {"category_ids": ["x"]}, False),
        ({}, {"category_ids": ["tech"]}, True),
        ({}, {"source_kinds": ["mail"]}, False),
        ({}, {"source_kinds": ["rss"]}, True),
        ({}, {"max_age_days": 1}, False),
        ({}, {"max_age_days": 3}, True),
        ({}, {"query": "nomatch"}, False),
        ({}, {"query": "title"}, True),
    ],
)
def test_story_matches_branches(
    story_kw: dict[str, Any], criteria: dict[str, Any], expected: bool
) -> None:
    assert sp.story_matches(_story(**story_kw), criteria, {1: "rss"}, NOW) is expected
