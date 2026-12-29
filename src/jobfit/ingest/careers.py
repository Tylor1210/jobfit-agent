"""Compare one posting vector to multiple views of the same verified evidence."""

import re
from dataclasses import dataclass

import numpy as np
import yaml
from pydantic import BaseModel, Field

from jobfit.config import ROOT
from jobfit.ingest.requirements import core_gaps
from jobfit.profile.models import Profile
from jobfit.rag.embedder import Vector
from jobfit.schemas import JobPosting


class Focus(BaseModel):
    titles: list[str] = Field(min_length=1)
    evidence: list[str] = Field(min_length=1)


class Careers(BaseModel):
    profiles: dict[str, Focus] = Field(min_length=1)
    domains: dict[str, list[str]]
    specialties: dict[str, list[str]]


@dataclass(frozen=True)
class CareerMatch:
    profile: str
    scores: dict[str, float]
    mentions: dict[str, str]
    supported: dict[str, list[str]]
    listed_only: list[str]
    unverified: list[str]
    specialties: list[str]
    adjustment: float
    core_gaps: list[str]


def terms(words: list[str]) -> re.Pattern[str]:
    # Keep C++ and Next.js literal and avoid Java matching JavaScript.
    return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, words)) + r")(?!\w)", re.I)


class CareerMatcher:
    def __init__(self, profile: Profile, vectors: dict[str, Vector]):
        config = Careers.model_validate(
            yaml.safe_load((ROOT / "config/career_profiles.yaml").read_text())
        )
        self.views: dict[str, tuple[Vector, re.Pattern[str], set[str]]] = {}
        for name, focus in config.profiles.items():
            missing = set(focus.evidence) - vectors.keys()
            if missing:
                raise ValueError(f"{name}: unknown evidence {sorted(missing)}")
            center = np.stack([vectors[k] for k in focus.evidence]).mean(axis=0)
            self.views[name] = (
                center / max(float(np.linalg.norm(center)), 1e-9),
                terms(focus.titles),
                set(focus.evidence),
            )

        bullets = [b for role in profile.experience for b in role.bullets]
        bullets.extend(b for service in profile.military for b in service.bullets)
        self.skills: dict[str, tuple[re.Pattern[str], list[str]]] = {}
        known: set[str] = set()
        demonstrated: set[str] = set()
        for skill in profile.all_skills():
            # Exclude ambiguous aliases like "next" in "next generation".
            words = [
                w
                for w in [skill.name, *skill.aliases]
                if w.lower()
                not in {
                    "next",
                    "excel",
                    "sub-agents",
                    "observability",
                    "serverless",
                    "edge computing",
                    "logistics",
                    "onboarding",
                    "middleware",
                    "automated testing",
                    "unit testing",
                    "ci/cd",
                    "continuous integration",
                    "embeddings",
                    "streaming responses",
                    "state machines",
                    "react native",
                    "data pipelines",
                    "sales development",
                    "node",
                    "express",
                    "training",
                    "inventory",
                    "containers",
                    "ts",
                    "js",
                }
            ]
            if not words:
                continue
            known.update(w.lower() for w in words)
            ids = sorted(b.id for b in bullets if skill.id in b.skills or b.id in skill.evidence)
            if ids:
                demonstrated.update(w.lower() for w in words)
            self.skills[skill.id] = (terms(words), ids)
        self.specialties = {
            name: terms([name])
            for name, words in config.specialties.items()
            if not demonstrated.intersection(w.lower() for w in words)
        }
        self.domains = {
            label: terms(words)
            for label, words in config.domains.items()
            if not demonstrated.intersection(w.lower() for w in words)
        }
        lexicon = yaml.safe_load((ROOT / "config/tech_lexicon.yaml").read_text())["terms"]
        # Include newly documented technologies without treating every domain label as a tool.
        for word in lexicon:
            key = word.lower()
            if key in known:
                continue
            sources = sorted({row.source for row in profile.skill_history if key in row.skills})
            if sources:
                known.add(key)
                self.skills["skill." + key] = (terms([word]), sources)
        self.known = terms(sorted(known))
        self.unknown = terms(
            [
                w
                for w in lexicon
                if w.lower() not in known
                and w.lower()
                not in {"go", "r", "smartsheet", "workday", "stripe", "windows", "apple"}
            ]
        )

    def gaps(self, text: str, *, extracted: bool = False) -> list[str]:
        return core_gaps(
            text,
            self.unknown,
            self.domains,
            lambda s: bool(self.known.search(s)),
            extracted=extracted,
        )

    def match(self, job: JobPosting, vector: Vector, sim: float) -> CareerMatch:
        text = job.title + "\n" + job.description
        mentions = {
            k: m[0] for k, (pattern, _) in self.skills.items() if (m := pattern.search(text))
        }
        matched = {k: self.skills[k][1] for k in mentions}
        backed = {k: ids for k, ids in matched.items() if ids}
        listed = sorted(matched.keys() - backed.keys())
        unknown = sorted(
            {
                m[0].lower()
                for m in self.unknown.finditer(text)
                if m[0].lower() != job.company.lower()
            }
        )
        gaps = [name for name, pattern in self.specialties.items() if pattern.search(job.title)]
        scores = {}
        for name, (center, title, ids) in self.views.items():
            overlap = sum(bool(ids.intersection(refs)) for refs in backed.values())
            scores[name] = round(
                float(vector @ center)
                + 0.09 * bool(title.search(job.title))
                + 0.045
                * any(
                    " " in m[0] and m[0].lower() != "software engineer"
                    for m in title.finditer(job.title)
                )
                + 0.015 * min(overlap, 4),
                4,
            )
        best = max(scores, key=lambda k: scores[k])
        # Bounded adjustments: technology mentions may be examples or alternatives.
        delta = (
            0.4 * (scores[best] - sim) + 0.012 * min(len(backed), 4) + 0.003 * min(len(listed), 3)
        )
        critical = self.gaps(job.description)
        # Incidental mentions are reported only. Do not stack a second full specialty penalty.
        if critical and not gaps:
            delta -= min(0.18, 0.09 + 0.03 * len(critical))
        # General stack overlap cannot stand in for an unsupported core specialty.
        if gaps:
            delta = min(delta, 0.0) - 0.16
        return CareerMatch(
            best, scores, mentions, backed, listed, unknown, gaps, round(delta, 4), critical
        )
