"""Fit graph: sanitize -> extract_requirements -> retrieve_evidence -> score_fit -> save.

Runs on each candidate job (daily ingestion top-N, manual "Add job", evals).
Entry point: run_fit(job, deps). One trace per run.
"""

from __future__ import annotations

import itertools
import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from jobfit.graphs import prompts
from jobfit.graphs.common import Deps, State, node, stop_on_error
from jobfit.graphs.sanitize import sanitize, wrap
from jobfit.ingest.config import load_ingest_config
from jobfit.ingest.prefilter import is_local, location_ok
from jobfit.ingest.ranking import geography
from jobfit.profile.history import DURATION, check_history
from jobfit.profile.loader import profile_version
from jobfit.profile.models import Profile
from jobfit.rag.store import search_evidence
from jobfit.schemas import (
    Assessment,
    EvidenceRef,
    FitOut,
    FitResult,
    JobPosting,
    Requirement,
    RequirementsOut,
    Status,
    Verdict,
)

MAX_REQUIREMENTS = 15
MIN_REQUIREMENTS = 2
EVIDENCE_PER_REQ = 5
_PER_KIND = {
    "bullet": 3,
    "skill": 2,
    "summary": 1,
    "education": 1,
    "certification": 1,
    "contact": 1,
}

# WHY: the score is computed in code, not by the model, so a posting cannot talk its way to a
# high number (injection defense) and scores are consistent across providers.
_WEIGHT = {"required": 3.0, "preferred": 1.0}
# WHY: a resume can't prove soft skills ("strong communication") or logistics (remote, travel,
# relocation, work authorization), so models mark them partial or missing on every job.
# Soft skills count half; logistics don't count at all (the prefilter already handles location).
_CATEGORY_WEIGHT = {"soft_skill": 0.5, "location": 0.0}
_CREDIT = {"met": 1.0, "partial": 0.5, "missing": 0.0}
# A missing *required* item in these categories caps the score: no amount of tool overlap makes
# up for 8+ years asked vs ~4 held, or a clearance Tylor does not have.
_KNOCKOUT = {"years_experience", "clearance", "education"}
KNOCKOUT_CAP = 54
# Asked for far more years than Tylor has (less than 60% of the ask, e.g. 4 vs 8+): not a fit,
# however well the tools line up. Also enforced in code so the model can't call it "partial".
SEVERE_YEARS_RATIO = 0.6
SEVERE_YEARS_CAP = 34
_YEARS = re.compile(r"(\d+)\s*\+?\s*(?:(?:-|to|\u2013)\s*(\d+)\s*)?\+?\s*years?", re.I)


def required_years(text: str) -> int | None:
    """Lowest number of years a requirement asks for: "8+ years" -> 8, "1-3 years" -> 1."""
    nums = [int(m.group(1)) for m in _YEARS.finditer(text)]
    return min(nums) if nums else None


def judge_years(text: str, have: int) -> Status | None:
    need = required_years(text)
    if need is None:
        return None
    if have >= need:
        return "met"
    return "partial" if have >= need * 0.75 else "missing"


class FitState(TypedDict, total=False):
    job: JobPosting
    trace_id: str
    trace_root: str | None
    career_profile: str
    clean_text: str
    flags: list[str]
    requirements: list[Requirement]
    evidence: dict[str, list[EvidenceRef]]
    fit: FitResult
    error: str
    error_node: str


def verdict_for(score: int) -> Verdict:
    if score >= 75:
        return "strong"
    if score >= 55:
        return "moderate"
    if score >= 35:
        return "weak"
    return "not_a_fit"


def compute_score(assessments: list[Assessment], years_have: int | None = None) -> int:
    if not assessments:
        return 0

    def w(a: Assessment) -> float:
        return _WEIGHT[a.requirement.kind] * _CATEGORY_WEIGHT.get(a.requirement.category, 1.0)

    total = sum(w(a) for a in assessments)
    if total == 0:
        return 0
    got = sum(w(a) * _CREDIT[a.status] for a in assessments)
    score = round(100 * got / total)
    knocked = any(
        a.requirement.kind == "required"
        and a.status == "missing"
        and a.requirement.category in _KNOCKOUT
        for a in assessments
    )
    if years_have is not None:
        for a in assessments:
            need = required_years(a.requirement.text)
            if (
                a.requirement.kind == "required"
                and a.requirement.category == "years_experience"
                and need
                and years_have < need * SEVERE_YEARS_RATIO
            ):
                return min(score, SEVERE_YEARS_CAP)
    return min(score, KNOCKOUT_CAP) if knocked else score


# Only unqualified duration claims may inherit the profile total. Unknown wording
# stays scoped so adding a new technology cannot silently create tenure.
_GENERAL = re.compile(
    r"(?:(?:minimum(?: of)?|at least) )?(?:of )?(?:professional |total |technical |general )*"
    r"(?:experience (?:in )?)?(?:building (?:production )?software|software engineering|"
    r"software development|experience)?(?: experience)?",
    re.I,
)
_AUTH = re.compile(
    r"work authori[sz]|authori[sz]ed to work|sponsorship|\bvisa\b|"
    r"eligible to work|right to work|citizenship|work permit",
    re.I,
)
_EVAL = re.compile(
    r"\b(?:evals?|evaluations?|golden datasets?|eval scorers?|regression suites?)\b", re.I
)


def general_years(text: str) -> bool:
    return bool(_GENERAL.fullmatch(" ".join(_YEARS.sub("", text).strip(" .").split())))


def tenure(
    text: str, status: Status, cited: list[EvidenceRef], profile: Profile, note: str
) -> tuple[Status, list[EvidenceRef], str]:
    overall = judge_years(text, profile.years_experience)
    history = check_history(text, profile.skill_history)
    if history:
        meets, ids, reason, exact = history
        index = profile.evidence_index()
        refs = [EvidenceRef(id=i, text=index[i], score=1.0) for i in ids]
        if meets:
            return "met", refs, reason
        if overall != "missing" and (status != "missing" or exact):
            return "partial", refs, reason
        return "missing", refs, reason
    if overall is None and not DURATION.search(text):
        return status, cited, note
    summary = profile.summary[0]
    if overall is not None and general_years(text):
        ref = EvidenceRef(id=summary.id, text=summary.text, score=1.0)
        return overall, [ref], f"{profile.years_experience} years of overall technical experience."
    if overall == "missing":
        return "missing", cited, "Requested duration exceeds total technical experience."
    if status == "met":
        related = [e for e in cited if e.id.startswith(("exp.", "skill.", "proj.", "mil."))]
        # WHY: enough total years with only the summary cited is unverified, not absent. "missing"
        # here trips the knockout cap and hid good matches (Smartsheet: 80 -> 54).
        # GOTCHA: a sum.* citation is usually dropped upstream (not retrieved per requirement).
        total = EvidenceRef(id=summary.id, text=summary.text, score=1.0)
        refs = related or ([total] if overall == "met" else [])
        return ("partial" if refs else "missing"), refs, "Specialty duration is unverified."
    return status, cited, note


def eligibility(job: JobPosting, items: list[Assessment]) -> tuple[str, list[str]]:
    cfg = load_ingest_config().prefilter
    label, weight = geography(job, is_local(job, cfg), cfg.local_bonus)
    checks = []
    if not location_ok(job, cfg) or weight < 0:
        checks.append("Confirm location eligibility: " + (job.location or "unspecified"))
    for a in items:
        r = a.requirement
        if (
            r.kind == "required"
            and a.status != "met"
            and r.category in {"location", "clearance", "education", "certification"}
        ):
            checks.append(r.text)
    return label, checks


def exact_skill_index(profile: Profile) -> list[tuple[str, str, re.Pattern[str]]]:
    """(skill id, chunk-style text, matcher) for every skill name and alias, longest first."""
    out: list[tuple[str, str, re.Pattern[str]]] = []
    for cat in profile.skills:
        for sk in cat.items:
            for name in [sk.name.split(" (")[0], *sk.aliases]:
                # Also match the run-together form ("NodeJS" for "Node.js").
                variants = {name, name.replace(".", "").replace(" ", "")}
                for v in variants:
                    if len(v) < 2:
                        continue
                    rx = re.compile(rf"(?<![\w.]){re.escape(v)}(?![\w])", re.I)
                    out.append((sk.id, f"Skill in {cat.category}: {sk.name}", rx))
    return sorted(out, key=lambda t: -len(t[2].pattern))


def exact_skill_hits(
    text: str, index: list[tuple[str, str, re.Pattern[str]]]
) -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    for sid, chunk_text, rx in index:
        if sid not in seen and rx.search(text):
            seen[sid] = chunk_text
    return list(seen.items())


def build_fit_graph(deps: Deps) -> CompiledStateGraph[Any, Any, Any, Any]:
    @node("sanitize", deps)
    def sanitize_node(state: State) -> State:
        job: JobPosting = state["job"]
        s = sanitize(job.description)
        return {"clean_text": s.text, "flags": s.flags}

    @node("extract_requirements", deps)
    def extract(state: State) -> State:
        job: JobPosting = state["job"]
        user = f"Role: {job.title}\nCompany: {job.company}\n\n{wrap(state['clean_text'])}"
        res = deps.llm.structured(
            "extract_requirements", prompts.EXTRACT_REQUIREMENTS, user, RequirementsOut
        )
        seen: set[str] = set()
        reqs: list[Requirement] = []
        for r in res.output.requirements:
            key = r.text.strip().lower()
            if key and key not in seen and len(reqs) < MAX_REQUIREMENTS:
                seen.add(key)
                req = Requirement(id=f"r{len(reqs) + 1}", **r.model_dump())
                if _AUTH.search(req.text) and req.category != "clearance":
                    req.category = "location"
                reqs.append(req)
        return {"requirements": reqs}

    skill_names = exact_skill_index(deps.profile)

    @node("retrieve_evidence", deps)
    def retrieve(state: State) -> State:
        ev: dict[str, list[EvidenceRef]] = {}
        matched_skills: dict[str, set[str]] = {}
        for r in state["requirements"]:
            hits = search_evidence(deps.store, r.text, _PER_KIND)[:EVIDENCE_PER_REQ]
            refs = [EvidenceRef(id=h.id, text=h.text, score=round(h.score, 3)) for h in hits]
            # Hybrid retrieval: a skill named verbatim in the requirement is always evidence.
            # WHY: vector search alone missed Node.js for "two or more of .Net, NodeJS, Python,
            # Java, Ruby" (one embedding per requirement blurs a list of five languages).
            have = {e.id for e in refs}
            exact = exact_skill_hits(r.text, skill_names)
            matched_skills[r.id] = {sid for sid, _ in exact}
            for sid, text in exact:
                if sid not in have:
                    refs.append(EvidenceRef(id=sid, text=text, score=1.0))
                    have.add(sid)
            ev[r.id] = refs
        job = state["job"].model_copy(update={"description": state["clean_text"]})
        matcher = deps.matcher
        vector = matcher.vectors([job])[0]
        career = matcher.careers.match(job, vector, matcher.similarity(vector))
        focus = matcher.careers.views[career.profile][2]
        index = deps.profile.evidence_index()
        for r in state["requirements"]:
            refs = ev[r.id]
            skills = matched_skills[r.id]
            if _EVAL.search(r.text):
                skills.add("skill.llm_evals")
            linked = [b.id for b in deps.profile.all_bullets() if skills.intersection(b.skills)]
            priority = sorted(linked, key=lambda sid: sid not in focus)[:3]
            if r.category == "location":
                priority.append("contact.location")
            for sid in priority:
                if not any(e.id == sid for e in refs):
                    refs.append(EvidenceRef(id=sid, text=index[sid], score=1.0))
        return {"evidence": ev, "career_profile": career.profile}

    @node("score_fit", deps)
    def score(state: State) -> State:
        job: JobPosting = state["job"]
        reqs: list[Requirement] = state["requirements"]
        ev: dict[str, list[EvidenceRef]] = state["evidence"]
        if sum(r.category != "location" for r in reqs) < MIN_REQUIREMENTS:
            # WHY: no requirements means "can't tell", not "bad fit". Skip the paid call and
            # mark it unknown so the dashboard can say "open the posting" instead of scoring 0.
            return {
                "fit": FitResult(
                    scorer_version="v4",
                    career_profile=state["career_profile"],
                    fit_score=0,
                    verdict="unknown",
                    verdict_line="Too little posting text to assess; open the original listing.",
                    assessments=[],
                    top_gaps=[],
                    injection_flags=state.get("flags", []),
                )
            }
        # Token budget: the model sees requirements + retrieved evidence, not the posting again.
        lines = [
            f"Role: {job.title} at {job.company}",
            f"Career profile: {state['career_profile']}",
            f"Overall technical experience: {deps.profile.years_experience} years",
            "<requirements>",
        ]
        for r in reqs:
            lines.append(f"[{r.id}] ({r.kind}, {r.category}) {r.text}")
            lines += [f"    - {e.id}: {e.text[:380]}" for e in ev.get(r.id, [])]
        lines.append("</requirements>")
        res = deps.llm.structured("score_fit", prompts.SCORE_FIT, "\n".join(lines), FitOut)

        by_req = {a.req_id: a for a in res.output.assessments}
        assessments: list[Assessment] = []
        core: set[str] = set()
        for r in reqs:
            a = by_req.get(r.id)
            allowed = {e.id: e for e in ev.get(r.id, [])}
            # Anti-hallucination: keep only IDs that were actually retrieved for this requirement.
            cited = [allowed[i] for i in dict.fromkeys(a.evidence_ids if a else []) if i in allowed]
            status: Status = a.status if a else "missing"
            note = a.note if a else "not assessed"
            if r.category == "years_experience" or DURATION.search(r.text):
                status, cited, note = tenure(r.text, status, cited, deps.profile, note)
            if _AUTH.search(r.text):
                status, cited, note = (
                    "missing",
                    [],
                    "Confirm authorization separately from residence.",
                )
            if r.kind == "required" and r.category in {
                "technical_skill",
                "tool",
                "domain",
                "years_experience",
            }:
                absent = deps.matcher.careers.gaps(r.text, extracted=True)
                if absent:
                    core.update(absent)
                    if status == "met":
                        status = "partial"
                    note = "Unverified: " + ", ".join(absent)
            if status != "missing" and not cited:
                status, note = "missing", f"no valid evidence cited ({note})"
            assessments.append(Assessment(requirement=r, status=status, evidence=cited, note=note))

        technical = [
            a
            for a in assessments
            if a.requirement.category in {"technical_skill", "tool", "domain"}
        ]
        experience = [a for a in assessments if a.requirement.category == "years_experience"]
        fit_score = compute_score(assessments, deps.profile.years_experience)
        if core:
            fit_score = min(fit_score, KNOCKOUT_CAP)
        geo, checks = eligibility(job, assessments)
        # Model prose can disagree with the evidence checks. Derive gaps from final decisions.
        gaps = [
            a.requirement.text
            for a in sorted(
                assessments, key=lambda a: (a.requirement.kind != "required", a.status != "missing")
            )
            if a.status != "met" and a.requirement.category != "location"
        ][:3]
        fit = FitResult(
            scorer_version="v4",
            technical_score=compute_score(technical) if technical else None,
            experience_score=compute_score(experience, deps.profile.years_experience)
            if experience
            else None,
            career_profile=state["career_profile"],
            geography=geo,
            eligibility_checks=checks,
            core_gaps=sorted(core),
            fit_score=fit_score,
            verdict=verdict_for(fit_score),
            verdict_line=res.output.verdict_line.strip(),
            assessments=assessments,
            top_gaps=gaps,
            injection_flags=state.get("flags", []),
        )
        return {"fit": fit}

    @node("save", deps)
    def save(state: State) -> State:
        job: JobPosting = state["job"]
        fit: FitResult = state["fit"]
        url = deps.llm.tracer.url(state["trace_id"]) if state.get("trace_id") else None
        if url:
            fit = fit.model_copy(update={"trace_url": url})
        fit = fit.model_copy(update={"profile_version": profile_version()})
        deps.repo.upsert_job(job)
        deps.repo.save_fit(job.id, fit)
        return {"fit": fit}

    g: Any = StateGraph(FitState)
    for name, fn in [
        ("sanitize", sanitize_node),
        ("extract_requirements", extract),
        ("retrieve_evidence", retrieve),
        ("score_fit", score),
        ("save", save),
    ]:
        g.add_node(name, fn)
    g.add_edge(START, "sanitize")
    order = ["sanitize", "extract_requirements", "retrieve_evidence", "score_fit", "save"]
    for a, b in itertools.pairwise(order):
        g.add_conditional_edges(a, stop_on_error(b), [b, END])
    g.add_edge("save", END)
    graph: CompiledStateGraph[Any, Any, Any, Any] = g.compile()
    return graph


def run_fit(job: JobPosting, deps: Deps) -> FitState:
    graph = build_fit_graph(deps)
    tracer = deps.llm.tracer
    with tracer.run(
        "fit_graph", input={"job_id": job.id, "title": job.title}, company=job.company
    ) as trace:
        out: FitState = graph.invoke(
            {
                "job": job,
                "trace_id": trace.trace_id,  # type: ignore[assignment]
                "trace_root": trace.id,
            }
        )
        fit = out.get("fit")
        trace.update(
            output={"fit_score": fit.fit_score if fit else None, "error": out.get("error")}
        )
    tracer.flush()
    return out
