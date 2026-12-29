from datetime import date

import pytest
from pydantic import ValidationError

from jobfit.graphs.common import Deps
from jobfit.graphs.fit import tenure
from jobfit.profile.history import SkillPeriod, check_history


def test_overlap_and_context(deps: Deps) -> None:
    first = SkillPeriod(
        source="exp.tycodes.4", context="project", skills=["python"], start="2024-01", end="2024-09"
    )
    second = SkillPeriod(
        source="exp.tycodes.7",
        context="client",
        skills=["python"],
        production=True,
        start="2024-07",
        end="present",
    )
    history = [first, second]
    now = date(2025, 1, 15)
    for phrase, expected in [
        ("1-2 years of Python", True),
        ("13 months Python", False),
        ("6+ months professional experience with Python", True),
        ("1 year Python in production", False),
        ("1 year Python and Java", False),
    ]:
        result = check_history(phrase, history, now)
        assert result and result[0] is expected
    assert check_history("1 year Python and 2 years Java", history, now) is None
    profile = deps.profile.model_copy(update={"skill_history": [first]})
    status, refs, _ = tenure("6 months of Python", "missing", [], profile, "")
    assert status == "met" and refs[0].id == first.source


def test_observation_is_not_duration() -> None:
    row = SkillPeriod(
        source="exp.fairman.2", context="professional", skills=["sql"], observed="2024-10/2025-02"
    )
    result = check_history("1 month SQL", [row], date(2026, 1, 1))
    assert result and not result[0] and "unverified" in result[2]
    with pytest.raises(ValidationError):
        SkillPeriod(source="x", context="project", skills=["sql"], start="2024-02", end="2024-01")


def test_partial_credit_for_dated_observation(deps: Deps) -> None:
    text = "1+ years of experience designing and developing applications using Angular"
    status, refs, note = tenure(text, "missing", [], deps.profile, "")
    assert status == "partial" and "unverified" in note
    assert any(ref.id == "hist.frameworks" for ref in refs)


def test_alternative_roles_use_independent_durations(deps: Deps) -> None:
    history = deps.profile.skill_history
    text = "3+ years of experience as a full-stack or frontend-heavy engineer"
    result = check_history(text, history, date(2026, 12, 27))
    assert result and result.meets and result.sources == ["hist.frontend"]
    assert "53 documented months" in result.note
    paid = check_history("3 years of professional frontend experience", history, date(2026, 12, 27))
    assert paid and not paid.meets
