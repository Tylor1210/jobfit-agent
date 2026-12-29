"""Soft ranking adjustments. Eligibility and the semantic cutoff stay independent."""

import re
from dataclasses import dataclass

from jobfit.schemas import JobPosting

_YEARS = re.compile(
    r"\b(\d{1,2})(?:\s*(?:[-\u2013\u2014]|to)\s*\d{1,2})?\s*\+?\s*(?:years?|yrs?)\b"
    r"(?=\s+(?:of\s+)?(?:(?:[\w/-]+\s+){0,5}(?:experience|engineering|development)\b|in\b|as\b|"
    r"building|developing|designing|managing|leading|working|shipping|writing|operating))",
    re.I,
)
_SENIOR = re.compile(r"\b(?:sr|senior|lead|staff|principal|manager)\b", re.I)
# Levels above mid. GOTCHA: "lead" is also a sales word (lead generation), and a bare 3 is not a
# level ("Tier 3", "Web 3"), so a digit counts only right after the job noun.
_LEVEL = re.compile(
    r"\b(?:sr|senior|staff|principal|iii|iv|lead(?!s?[\s-]+(?:gen|qual|management|to\b)))\b"
    r"|\b(?:engineer|developer|programmer|analyst|architect|administrator|consultant|specialist|"
    r"scientist)\s+[3-9]\b",
    re.I,
)
_US_REMOTE = re.compile(
    r"\bremote[\s,(:/-]*(?:u\.?s\.?a?|united states|worldwide|florida|fl)\b"
    r"|\b(?:usa?|united states|florida|fl|worldwide)[ ,/-]+remote\b",
    re.I,
)


@dataclass(frozen=True)
class RankDetails:
    years: int | None
    preferred: bool
    senior: bool
    specialty_only: bool
    geography: str
    experience_delta: float
    location_delta: float


def too_senior(title: str) -> bool:
    """Title names a level above mid: drives the board's "Too senior" label and sort order."""
    return bool(_LEVEL.search(title))


def experience(text: str) -> tuple[int | None, bool]:
    """Strongest stated minimum, never a sum of overlapping requirements."""
    required: list[int] = []
    preferred: list[int] = []
    optional = False
    for line in text.lower().splitlines():
        heading = line.strip(" #:*-")
        if heading in {"preferred qualifications", "nice to have", "bonus points"}:
            optional = True
        elif heading in {"minimum qualifications", "requirements", "required qualifications"}:
            optional = False
        for match in _YEARS.finditer(line):
            before = re.split(r"[.!?]", line[: match.start()])[-1]
            after = re.split(r"[.!?]", line[match.end() :])[0]
            soft = optional or re.search(
                r"\b(preferred|ideally|nice to have|a plus)\b", before + " " + after
            )
            (preferred if soft else required).append(int(match[1]))
    if required:
        return max(required), False
    return max(preferred, default=None), bool(preferred)


def geography(job: JobPosting, local: bool, bonus: float) -> tuple[str, float]:
    loc = job.location or ""
    if re.search(
        r"\b(?:excluding|except|not available in)\s+(?:florida|fl)\b", job.description, re.I
    ):
        return "Florida exclusion", -0.25
    if re.search(r"\b(?:remote|work) (?:only )?in (?!florida\b)[a-z ]+ only\b", loc, re.I):
        return "Regional remote, verify Florida", -0.20
    if local:
        return "South Florida", bonus
    if _US_REMOTE.search(loc) or loc.lower() in {"anywhere", "worldwide"}:
        return "US or worldwide remote", 0.02
    if re.search(r"\bremote\s*[-:(]\s*(?!unspecified\b)[a-z]", loc, re.I):
        return "Regional remote, verify Florida", -0.20
    if job.remote and re.search(r"\b(?:united states|usa?|florida|fl)\b", loc, re.I):
        return "Remote flag, verify coverage", -0.02
    return "Location unclear", -0.06


def details(job: JobPosting, available: int, local: bool, bonus: float) -> RankDetails:
    years, preferred = experience(job.description)
    senior = bool(_SENIOR.search(job.title)) or too_senior(job.title)
    # Total career years do not establish tenure in a particular specialty.
    # A skill-specific minimum alone cannot earn an early-career bonus.
    specialty_only = years is not None and not any(
        int(m[1]) == years
        and re.search(
            r"\b(?:software|developer|engineering|full[ -]?stack|professional|relevant|"
            r"programming|developing applications)\b",
            job.description[m.end() : m.end() + 85].split("\n")[0],
            re.I,
        )
        for m in _YEARS.finditer(job.description)
    )
    delta = -0.04 if senior else 0.0
    if years is not None:
        gap = years - available
        if gap > 0:
            delta -= min(0.24, 0.08 + 0.04 * gap) * (0.35 if preferred else 1)
        elif not senior and not preferred and not specialty_only:
            delta += min(0.09, -gap * 0.03)
    label, adjustment = geography(job, local, bonus)
    return RankDetails(years, preferred, senior, specialty_only, label, round(delta, 4), adjustment)
