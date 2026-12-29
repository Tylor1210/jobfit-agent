import pytest

from jobfit.graphs.common import Deps
from jobfit.graphs.fit import KNOCKOUT_CAP, run_fit, tenure
from jobfit.llm.fake import FakeProvider
from jobfit.schemas import (
    AssessmentOut,
    EvidenceRef,
    FitOut,
    JobPosting,
    RequirementOut,
    RequirementsOut,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Strong Java and Spring experience", {"java", "spring"}),
        ("Competencies\n- GraphQL\n- Python/Flask\nOur tech stack\nAWS", {"graphql", "flask"}),
        ("Strong JavaScript experience", set()),
        ("Python or Java required", set()),
        ("Experience with cloud technologies (AWS, Azure, etc.)", set()),
        ("Experience with AWS preferred", set()),
        ("Nice to have:\nKubernetes\nRequirements:\nJava", {"java"}),
        ("No prior experience with AWS required", set()),
        ("Hands-on experience with AWS for production workloads.", {"aws"}),
        ("Strong storage fundamentals, including replication", {"Storage systems"}),
        ("Experience debugging firmware", {"Embedded systems"}),
    ],
)
def test_core_skills(deps: Deps, text: str, expected: set[str]) -> None:
    assert set(deps.matcher.careers.gaps(text)) == expected


def test_specialty_cannot_inherit_tenure(deps: Deps) -> None:
    ref = EvidenceRef(id="sum.1", text=deps.profile.summary[0].text, score=1)
    for status in ("met", "partial", "missing"):
        out = tenure("2 years of privacy engineering", status, [ref], deps.profile, "")
        assert out[0] != "met"
    assert tenure("4 years of software engineering", "missing", [], deps.profile, "")[0] == "met"


def test_enough_total_years_is_partial_not_missing(deps: Deps) -> None:
    summary = EvidenceRef(id="sum.1", text=deps.profile.summary[0].text, score=1)
    text = "3 years relevant work experience or equivalent combination of experience and education"
    for cited in ([summary], []):  # the model's summary citation is often filtered out upstream
        status, refs, note = tenure(text, "met", cited, deps.profile, "")
        assert status == "partial" and [r.id for r in refs] == ["sum.1"] and "unverified" in note
    assert tenure(text, "missing", [], deps.profile, "")[0] == "missing"  # model saw no match
    too_many = text.replace("3 years", "10 years")
    assert tenure(too_many, "met", [summary], deps.profile, "")[0] == "missing"


def test_v4_retrieves_bullets_and_separates_logistics(
    deps: Deps, job: JobPosting, fake: FakeProvider
) -> None:
    job.location = "Remote - California"
    requirements = [
        RequirementOut(
            text="Design eval scorers and golden datasets",
            category="technical_skill",
            kind="required",
        ),
        RequirementOut(text="Java and Spring", category="tool", kind="required"),
        RequirementOut(text="Work authorization in the US", category="other", kind="required"),
        RequirementOut(text="Python", category="technical_skill", kind="required"),
    ]
    fake.script(RequirementsOut, RequirementsOut(requirements=requirements))
    fake.script(
        FitOut,
        FitOut(
            assessments=[
                AssessmentOut(req_id=f"r{i}", status="met", evidence_ids=[sid], note="ok")
                for i, sid in enumerate(
                    ["exp.tycodes.8", "skill.python", "contact.location", "skill.python"], 1
                )
            ],
            verdict_line="Match",
            top_gaps=[],
        ),
    )
    state = run_fit(job, deps)
    f = state["fit"]
    assert f.scorer_version == "v4" and f.career_profile
    assert f.technical_score is not None and f.experience_score is None
    assert f.assessments[0].status == "met"
    assert f.assessments[2].status == "missing"
    assert len(f.eligibility_checks) == 2
    assert f.core_gaps == ["java", "spring"] and f.fit_score <= KNOCKOUT_CAP
    assert "Work authorization in the US" not in f.top_gaps
    assert "Java and Spring" in f.top_gaps
