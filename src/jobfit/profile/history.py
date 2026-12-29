"""Conservative tenure checks. Observations never imply continuous use."""

import re
from datetime import date
from typing import Literal, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


def month(value: str) -> int:
    if not re.fullmatch(r"[1-9]\d{3}-(0[1-9]|1[0-2])", value):
        raise ValueError("Expected YYYY-MM")
    return int(value[:4]) * 12 + int(value[-2:])


class SkillPeriod(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source: str
    context: Literal["professional", "client", "project", "coursework"]
    production: bool = False
    skills: list[str] = Field(min_length=1)
    observed: str | None = None
    start: str | None = None
    end: str | None = None

    @model_validator(mode="after")
    def dates(self) -> Self:
        if self.observed is not None:
            dates = self.observed.split("/")
            if (
                self.start is not None
                or self.end is not None
                or len(dates) > 2
                or month(dates[0]) > month(dates[-1])
            ):
                raise ValueError("Invalid observation")
        elif (
            not self.start
            or not self.end
            or month(self.start) > (month(self.end) if self.end != "present" else 120000)
        ):
            raise ValueError("Expected an ordered interval")
        return self

    def months(self, as_of: date) -> range:
        if not self.start or not self.end:
            return range(0)
        stop = as_of.year * 12 + as_of.month
        if self.end != "present":
            stop = min(stop, month(self.end) + 1)
        return range(month(self.start), stop)


DURATION = re.compile(
    r"(?<![\d.])(\d+)\s*\+?\s*(?:(?:[-\u2013\u2014]|to)\s*\d+\s*\+?\s*)?(years?|yrs?|months?)\b",
    re.I,
)
ALIASES = {
    "frontend": r"front[ -]?end(?: web application)?",
    "fullstack": r"full[ -]?stack",
    "cloud": r"cloud(?: technologies)?",
    "rest": r"rest(?:ful)? (?:apis?|services)(?: using json)?",
    "ai_tools": r"ai (?:coding )?tools|leveraging ai to improve personal productivity",
    "llm": r"llm(?:-powered features)?",
    "agents": r"(?:llm )?agents?(?: systems)?",
    "cicd": r"ci/?cd",
    "postgresql": r"postgres(?:ql)?",
    "node": r"node(?:\.js)?",
}
PREFIX = (
    r"(?:(?:minimum|at least|of|professional|commercial|"
    r"experience|in|with|using|building|developing applications|developing|programming|"
    r"designing and developing applications|production|as|a|an) )*"
)
SUFFIX = r"(?: (?:development|engineering|experience|engineer|in production))*"


class HistoryCheck(NamedTuple):
    meets: bool
    sources: list[str]
    note: str
    exact: bool


def check_history(
    text: str, history: list[SkillPeriod], as_of: date | None = None
) -> HistoryCheck | None:
    matches = list(DURATION.finditer(text))
    if len(matches) != 1:
        return None
    m = matches[0]
    need = int(m[1]) * (1 if m[2].lower().startswith("month") else 12)
    phrase = " ".join(DURATION.sub(" ", text.lower()).strip(" .").split())
    phrase = re.sub(r"\s*\(version [0-9.+]+ preferred\)$", "", phrase)
    # A role can explicitly accept either background. Never combine their months.
    choices = re.fullmatch(
        r"(.*?)(full[ -]?stack|front[ -]?end) or "
        r"(full[ -]?stack|front[ -]?end)(?:-heavy)? engineer",
        phrase,
    )
    if choices:
        checks = [
            check_history(f"{m[0]} {choices[1]}{role} engineer", history, as_of)
            for role in (choices[2], choices[3])
        ]
        return next((c for c in checks if c and c.meets), next((c for c in checks if c), None))
    today = as_of or date.today()
    candidates = []
    for skill in {s for h in history for s in h.skills}:
        pattern = ALIASES.get(skill, re.escape(skill))
        if match := re.search(r"(?<!\w)(?:" + pattern + r")(?!\w)", phrase):
            candidates.append((match.start(), -len(match[0]), skill, pattern))
    for _, _, skill, pattern in sorted(candidates):
        exact = bool(re.fullmatch(PREFIX + "(?:" + pattern + ")" + SUFFIX, phrase))
        rows = [
            h
            for h in history
            if skill in h.skills
            and ("production" not in phrase or h.production)
            and (
                not re.search(r"\b(professional|commercial)\b", phrase)
                or h.context in ("professional", "client")
            )
            and (
                not h.observed or month(h.observed.split("/")[-1]) <= today.year * 12 + today.month
            )
            and (h.observed or h.months(today))
        ]
        if not rows:
            continue
        count = len({n for h in rows for n in h.months(today)})
        if count:
            rows = [h for h in rows if h.start]
        detail = (
            f"{count} documented months ({', '.join(sorted({h.context for h in rows if h.start}))})"
            if count
            else "activity documented, duration unverified"
        )
        note = f"{skill}: {detail} ({need} months requested)."
        if not exact:
            note += " Additional conditions need verification."
        return HistoryCheck(
            exact and count >= need, list(dict.fromkeys(h.source for h in rows)), note, exact
        )
    return None
