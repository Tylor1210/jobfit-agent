import pytest

from jobfit.graphs.common import Deps
from jobfit.ingest.careers import CareerMatch, CareerMatcher
from jobfit.ingest.prefilter import ProfileMatcher
from jobfit.rag.embedder import HashEmbedder
from jobfit.schemas import JobPosting


def match(deps: Deps, job: JobPosting) -> CareerMatch:
    matcher = ProfileMatcher(deps.profile, HashEmbedder())
    v = matcher.vectors([job])[0]
    return matcher.careers.match(job, v, matcher.similarity(v))


def test_skill_provenance(deps: Deps, job: JobPosting) -> None:
    job.description = "Python, Postgres, JavaScript, Next generation observability."
    result = match(deps, job)
    assert len(result.scores) == 6
    assert "exp.tycodes.7" in result.supported["skill.python"]
    assert result.mentions["skill.postgresql"] == "Postgres"
    assert "skill.javascript" in result.listed_only
    assert "skill.nextjs" not in result.mentions and "skill.langfuse" not in result.mentions
    assert "java" not in result.unverified


def test_specialty_does_not_claim_missing_skills(deps: Deps, job: JobPosting) -> None:
    job.title = "Software Engineer, Android"
    job.description = "Kotlin and Python"
    result = match(deps, job)
    assert result.specialties == ["Android"] and "kotlin" in result.unverified
    assert "skill.python" in result.supported
    assert result.adjustment < 0


def test_missing_evidence_fails_closed(deps: Deps) -> None:
    with pytest.raises(ValueError, match="unknown evidence"):
        CareerMatcher(deps.profile, {})
