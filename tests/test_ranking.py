import pytest

from jobfit.ingest.ranking import details, experience, too_senior
from jobfit.schemas import JobPosting


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "2\u20134 years of professional software engineering shipping production systems.\n"
            "1+ years building LLM-powered features.",
            (2, False),
        ),
        ("5 years of frontend engineering experience preferred", (5, True)),
        (
            "Minimum 3 years of experience building software.\nPreferred qualifications:\n"
            "8+ years of experience in cloud.",
            (3, False),
        ),
        ("Over 25 years of innovation. Sabbatical every 5 years.", (None, False)),
        ("2-5 years of relevant experience.", (2, False)),
    ],
)
def test_requirements(text: str, expected: tuple[int | None, bool]) -> None:
    assert experience(text) == expected


def test_experience_priority(job: JobPosting) -> None:
    def delta(text: str) -> float:
        job.description = text
        return details(job, 4, False, 0.08).experience_delta

    assert (
        delta("1 year of software development experience")
        > delta("1 year of experience in mobile development")
        == 0
    )
    assert delta("Minimum 5 years of experience") < delta("5 years of experience preferred") < 0
    job.title = "Senior Software Engineer"
    assert delta("3 years of professional experience") < 0


@pytest.mark.parametrize(
    ("title", "senior"),
    [
        ("Software Engineer III - AI SDLC Engineer (Remote)", True),
        ("Software Engineer 3", True),
        ("Sr. Developer", True),
        ("Senior Solutions Engineer", True),
        ("Lead Software Engineer", True),
        ("Software Engineer II", False),
        ("Software Engineer", False),
        ("Lead Generation Specialist", False),
        ("Tier 3 Support Specialist", False),
        ("Account Manager", False),
    ],
)
def test_too_senior(title: str, senior: bool) -> None:
    assert too_senior(title) is senior


def test_florida_priority(job: JobPosting) -> None:
    def delta(loc: str) -> float:
        job.location = loc
        return details(job, 4, False, 0.08).location_delta

    assert delta("Remote - California; West Coast - United States") < delta("Remote (US Only)")
    assert delta("Remote - California; Remote - Florida") > 0
    assert delta("Remote (unspecified)") < 0
    job.description = "Remote US, excluding Florida."
    assert delta("Remote USA") < 0
