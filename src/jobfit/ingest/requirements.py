"""Conservative core-skill signals shared by ranking and requirement assessment."""

import re
from collections.abc import Callable

_OPTIONAL = re.compile(
    r"\b(preferred|optional|bonus|nice[- ]to[- ]have|a plus|ideally|desirable)\b", re.I
)
_ALTERNATIVE = re.compile(
    r"\b(or|etc|either|e\.g|examples?|such as|equivalent|one of|similar|including)\b", re.I
)
_DEMAND = re.compile(
    r"\b(must|required|requirements?|proficiency|proficient|expertise|strong|hands.on|"
    r"minimum|solid|experience|years?|knowledge of|familiarity with|fluency)\b",
    re.I,
)
_SECTION = re.compile(
    r"^(?:what (?:you.ll|you will|we.re)|qualifications|requirements|"
    r"you (?:have|bring)|minimum|required|competencies|skills & experience)",
    re.I,
)


def core_gaps(
    text: str,
    unknown: re.Pattern[str],
    domains: dict[str, re.Pattern[str]],
    supported: Callable[[str], bool],
    *,
    extracted: bool = False,
) -> list[str]:
    """Only penalize a named technology with requirement context. Keep alternatives intact."""
    optional = False
    required = extracted
    gaps: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip(" -•#:*")
        if not line:
            continue
        if len(line) < 55 and not extracted:
            if line.lower() in {
                "preferred qualifications",
                "nice to have",
                "bonus",
                "preferred",
                "nice-to-have",
                "bonus points",
            }:
                optional = True
            elif _SECTION.search(line):
                optional = False
                required = True
            elif line.lower() in {
                "benefits",
                "perks",
                "about us",
                "our stack",
                "our tech stack",
                "responsibilities",
            }:
                required = False
        if optional:
            continue
        for clause in re.split(r"[;]|(?<=\.)\s+", line):
            clause = re.split(r"\(prefer(?:red)?\b", clause, flags=re.I)[0]
            if _OPTIONAL.search(clause) or re.search(r"\b(no|not|without)\b", clause, re.I):
                continue
            if not (required or _DEMAND.search(clause)):
                continue
            if (
                not extracted
                and not _DEMAND.search(clause)
                and len(clause) > 70
                and not re.match(r"^(?:you (?:have|know)|hands-on)", clause, re.I)
            ):
                continue
            if _ALTERNATIVE.search(clause) and supported(clause):
                continue
            for label, rx in domains.items():
                if rx.search(clause):
                    gaps.add(label)
            if _ALTERNATIVE.search(clause):
                continue
            for m in unknown.finditer(clause):
                gaps.add(m[0].lower())
    return sorted(gaps)
