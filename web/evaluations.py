"""Read-only views of published, versioned QA evaluation archives."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path
import re
import json
from statistics import median
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path as PathParam, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError, model_validator


ID = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$"
SHA = r"^[0-9a-f]{64}$"
Identifier = Annotated[str, Field(pattern=ID)]
Digest = Annotated[str, Field(pattern=SHA)]
RouteParam = Annotated[str, PathParam(pattern=ID)]
Status = Literal["answered", "error", "pending"]
Verdict = Literal["complete", "partial", "failed"]
Outcome = Literal["strict_pass", "complete", "citation_failure", "partial", "failed", "no_answer", "ungraded", "error", "pending"]


class Paper(BaseModel):
    title: str
    sha256: Digest
    pages: int = Field(ge=1)
    relative_pdf: str | None = None


class Page(BaseModel):
    doc_id: Identifier
    pdf_page: int = Field(ge=1)


class Reference(Page):
    anchor: str | None = None


class Citation(Page):
    label: str
    verified_quote: str | None = None


class Review(BaseModel):
    content: Verdict
    citation_support: Literal["supported", "insufficient"] | None = None
    note: str | None = None

    @property
    def strict_pass(self) -> bool:
        return self.content == "complete" and self.citation_support == "supported"


class Diagnostics(BaseModel):
    candidate_pages: list[Page] = Field(default_factory=list)
    model_calls: int | None = None
    image_inputs: int | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    calls_without_usage: int | None = None


class Answer(BaseModel):
    status: Status
    text: str | None = None
    answerability: str | None = None
    elapsed_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    review: Review | None = None
    citations: list[Citation] = Field(default_factory=list)
    diagnostics: Diagnostics | None = None
    warnings: list[str] = Field(default_factory=list)

    @property
    def stopped_before_answer(self) -> bool:
        return (self.status == "answered" and self.text == "已发布索引中未找到可以核对原文短引的 PDF 页。"
                and not self.citations and self.diagnostics is not None and not self.diagnostics.candidate_pages)

    @property
    def outcome(self) -> Outcome:
        if self.status != "answered":
            return self.status
        if self.stopped_before_answer:
            return "no_answer"
        if self.review is None:
            return "ungraded"
        if self.review.strict_pass:
            return "strict_pass"
        if self.review.content != "complete":
            return self.review.content
        return "citation_failure" if self.review.citation_support == "insufficient" else "ungraded"


class Turn(BaseModel):
    prompt: str
    reference_answer: str | None = None
    references: list[Reference] = Field(default_factory=list)
    answers: dict[Identifier, Answer]
    retries: dict[Identifier, Answer] = Field(default_factory=dict)


class Question(Turn):
    id: Identifier
    category: str
    split: str
    language: str
    tags: list[str] = Field(default_factory=list)
    followups: list[Turn] = Field(default_factory=list)


class EvaluationRoute(BaseModel):
    id: Identifier
    label: str
    backend: str
    model: str
    effort: str | None = None


class RunInfo(BaseModel):
    id: Identifier
    label: str
    date: date
    suite_id: Identifier
    suite_version: Identifier
    subset: str
    corpus_sha256: Digest
    corpus_documents: int = Field(ge=1)
    corpus_pages: int = Field(ge=1)
    native_generation: int | None = None
    retest_of: Identifier | None = None
    retested_questions: list[Identifier] = Field(default_factory=list)
    scoring: Literal["strict", "technical"] = "strict"
    routes: list[EvaluationRoute]


class Archive(BaseModel):
    schema_version: Literal[1] = 1
    info: RunInfo
    source_collection: str
    documents: dict[Identifier, Paper]
    questions: list[Question] = Field(min_length=1)

    @model_validator(mode="after")
    def check_links(self) -> Archive:
        route_ids = {route.id for route in self.info.routes}
        if not route_ids or len(route_ids) != len(self.info.routes):
            raise ValueError("评测路线为空或编号重复。")
        if len({question.id for question in self.questions}) != len(self.questions):
            raise ValueError("评测题号重复。")
        for question in self.questions:
            pages: list[Page] = []
            for turn in [question, *question.followups]:
                if not turn.answers or turn.answers.keys() - route_ids or turn.answers.keys() != question.answers.keys():
                    raise ValueError(f"{question.id} 的答卷与路线不匹配。")
                if any(key not in turn.answers or turn.answers[key].outcome not in ("error", "no_answer")
                       for key in turn.retries):
                    raise ValueError(f"{question.id} 的复跑缺少对应的首次报错或未作答记录。")
                pages.extend(turn.references)
                for answer in (*turn.answers.values(), *turn.retries.values()):
                    if answer.status == "answered" and not answer.text:
                        raise ValueError(f"{question.id} 的答卷缺少回答文本。")
                    pages.extend(answer.citations)
                    if answer.diagnostics:
                        pages.extend(answer.diagnostics.candidate_pages)
            for page in pages:
                paper = self.documents.get(page.doc_id)
                if paper is None or page.pdf_page > paper.pages:
                    raise ValueError(f"{question.id} 的评测来源超出冻结文献范围。")
        return self


class AnswerRow(BaseModel):
    status: Status
    outcome: Outcome
    content: Verdict | None
    citation_support: Literal["supported", "insufficient"] | None
    strict_pass: bool | None
    elapsed_seconds: float | None


class QuestionRow(BaseModel):
    id: Identifier
    prompt: str
    category: str
    split: str
    language: str
    tags: list[str]
    answers: dict[str, AnswerRow]


class QuestionPage(BaseModel):
    items: list[QuestionRow]
    total: int
    limit: int
    offset: int


class EvidenceLink(BaseModel):
    doc_id: str
    title: str
    pdf_page: int
    sha256: Digest
    url: str
    anchor: str | None = None
    label: str | None = None
    verified_quote: str | None = None


class AnswerDetail(AnswerRow):
    text: str | None
    answerability: str | None
    note: str | None
    citations: list[EvidenceLink]
    diagnostics: Diagnostics | None
    warnings: list[str]


class TurnDetail(BaseModel):
    prompt: str
    reference_answer: str | None
    references: list[EvidenceLink]
    answers: dict[str, AnswerDetail]
    retries: dict[str, AnswerDetail]


class QuestionDetail(TurnDetail):
    id: str
    followups: list[TurnDetail]
    category: str
    split: str
    language: str
    tags: list[str]


class Counts(BaseModel):
    scheduled: int
    answered: int
    no_answer: int
    content_graded: int
    strict_graded: int
    complete: int
    partial: int
    failed: int
    strict_pass: int
    error: int
    pending: int
    median_seconds: float | None
    retry_turns: int
    complete_after_retry: int


class RunSummary(BaseModel):
    info: RunInfo
    question_count: int
    turn_count: int
    totals: dict[str, Counts]


class PairedCounts(BaseModel):
    left_route: str
    right_route: str
    comparable: int
    both_pass: int
    left_only: int
    right_only: int
    neither_pass: int


class RunDetail(RunSummary):
    by_category: dict[str, dict[str, Counts]]
    by_split: dict[str, dict[str, Counts]]
    paired: PairedCounts | None


@lru_cache(maxsize=8)
def _read_archive(path: Path, mtime_ns: int, size: int) -> Archive:
    archive = Archive.model_validate_json(path.read_bytes())
    if archive.info.id != path.stem:
        raise ValueError("评测档案编号与文件名不一致。")
    return archive


def _load(path: Path) -> Archive:
    stamp = path.stat()
    return _read_archive(path, stamp.st_mtime_ns, stamp.st_size)


def _row(answer: Answer, technical: bool = False) -> AnswerRow:
    review = answer.review if answer.status == "answered" and not answer.stopped_before_answer else None
    outcome = review.content if technical and review else answer.outcome
    return AnswerRow(
        status=answer.status, outcome=outcome,
        content=review.content if review else None,
        citation_support=review.citation_support if review else None,
        strict_pass=review.strict_pass if not technical and review and outcome != "ungraded" else None,
        elapsed_seconds=answer.elapsed_seconds,
    )


def _question_score(question: Question, route: str, technical: bool, *, with_retry: bool = False) -> AnswerRow:
    turns = [question, *question.followups]
    rows = [_row(t.retries.get(route, t.answers[route]) if with_retry else t.answers[route], technical) for t in turns]
    if len(rows) == 1:
        return rows[0]
    # The published multiround protocol requires every turn to meet the threshold.
    order = ("error", "pending", "no_answer", "ungraded", "failed", "partial", "citation_failure", "complete", "strict_pass")
    weakest = min(rows, key=lambda r: order.index(r.outcome))
    durations = [r.elapsed_seconds for r in rows]
    return weakest.model_copy(update={"elapsed_seconds": sum(durations) if None not in durations else None})


def _counts(questions: list[Question], info: RunInfo) -> dict[str, Counts]:
    totals = {}
    technical = info.scoring == "technical"
    for route in info.routes:
        selected = [q for q in questions if route.id in q.answers]
        rows = [_question_score(q, route.id, technical) for q in selected]
        timing = [r.elapsed_seconds for r in rows if r.status == "answered" and r.elapsed_seconds is not None]
        totals[route.id] = Counts(
            scheduled=len(rows), answered=sum(r.status == "answered" and r.outcome != "no_answer" for r in rows),
            no_answer=sum(r.outcome == "no_answer" for r in rows),
            content_graded=sum(r.content is not None for r in rows),
            strict_graded=sum(r.strict_pass is not None for r in rows),
            complete=sum(r.content == "complete" for r in rows), partial=sum(r.content == "partial" for r in rows),
            failed=sum(r.content == "failed" for r in rows), strict_pass=sum(r.strict_pass is True for r in rows),
            error=sum(r.status == "error" for r in rows), pending=sum(r.status == "pending" for r in rows),
            median_seconds=round(median(timing), 2) if timing else None,
            retry_turns=sum(route.id in t.retries for q in selected for t in [q, *q.followups]),
            complete_after_retry=sum(_question_score(q, route.id, technical, with_retry=True).content == "complete" for q in selected),
        )
    return totals


def _summary(archive: Archive) -> RunSummary:
    return RunSummary(info=archive.info, question_count=len(archive.questions),
                      turn_count=sum(1 + len(q.followups) for q in archive.questions),
                      totals=_counts(archive.questions, archive.info))


def _paired(archive: Archive) -> PairedCounts | None:
    if len(archive.info.routes) != 2:
        return None
    left, right = (route.id for route in archive.info.routes)
    pairs = []
    for question in archive.questions:
        if left in question.answers and right in question.answers:
            technical = archive.info.scoring == "technical"
            rows = [_question_score(question, key, technical) for key in (left, right)]
            pair = tuple((r.content == "complete" if r.content else None) if technical else r.strict_pass for r in rows)
            if None not in pair:
                pairs.append(pair)
    return PairedCounts(left_route=left, right_route=right, comparable=len(pairs),
                        both_pass=pairs.count((True, True)), left_only=pairs.count((True, False)),
                        right_only=pairs.count((False, True)), neither_pass=pairs.count((False, False)))


def _evidence_link(archive: Archive, source: Reference | Citation) -> EvidenceLink:
    paper = archive.documents[source.doc_id]
    path = f"/api/evaluations/runs/{archive.info.id}/documents/{source.doc_id}/pdf"
    return EvidenceLink(
        doc_id=source.doc_id, title=paper.title, pdf_page=source.pdf_page, sha256=paper.sha256,
        url=f"{path}?revision={paper.sha256}#page={source.pdf_page}",
        anchor=source.anchor if isinstance(source, Reference) else None,
        label=source.label if isinstance(source, Citation) else None,
        verified_quote=source.verified_quote if isinstance(source, Citation) else None,
    )


def build_router(pilot: Path) -> APIRouter:
    router = APIRouter(prefix="/api/evaluations", tags=["问答评测"])
    archives = pilot / "evaluation" / "published"

    def get_archive(run_id: str) -> Archive:
        try:
            return _load(archives / f"{run_id}.json")
        except FileNotFoundError as exc:
            raise HTTPException(404, "未找到评测批次。") from exc
        except (OSError, ValidationError, ValueError) as exc:
            raise HTTPException(503, "评测档案当前不可读取。") from exc

    replay = pilot / "evaluation/private/catalog_page_retest_20261201"

    @router.get("/catalog/questions/{question_id}/history")
    def catalog_history(question_id: RouteParam):
        bank = json.loads((Path(__file__).parent/"static/evaluation/catalog-v1.json").read_bytes())
        item = next((q for q in bank["questions"] if q["id"]==question_id),None)
        if item is None:
            raise HTTPException(404,"题库中没有此编号。")
        routes = {}
        for run_id in item["results"]:
            archive = get_archive(run_id)
            question = next(q for q in archive.questions if q.id==question_id)
            for lane in question.answers:
                turns = []
                for t in [question,*question.followups]:
                    a=t.retries.get(lane,t.answers[lane])
                    turns.append(dict(text=a.text, outcome=_row(a,technical=True).outcome,
                                      sources=[_evidence_link(archive,s) for s in a.citations]))
                routes[lane] = dict(turns=turns, run=run_id)
        return routes

    @router.get("/catalog/retest")
    def catalog_retest():
        path = replay / "selection.json"
        cases = json.loads(path.read_bytes()) if path.is_file() else []
        saved = {p.stem for p in (replay / "answers").glob("*.json")}
        grades = {p.stem: json.loads(p.read_bytes()) for p in (replay / "review").glob("*.json")}
        baseline_file = replay / "baseline_verdicts.json"
        baseline = json.loads(baseline_file.read_bytes()) if baseline_file.is_file() else {}
        items = {}
        for q in cases:
            names = [f"{q['id']}.{n+1}" for n in range(len(q["turns"]))]
            scores = [grades[k]["score"] for k in names if k in grades]
            items[q["id"]] = dict(turns=len(names), returned=sum(k in saved for k in names), graded=len(scores),
                                  score=min(scores) if len(scores)==len(names) else None,
                                  old_complete=all(baseline.get(k)=="complete" for k in names),
                                  control=q["reasons"]==["原本答全的回归对照"])
        return {"items":items}

    @router.get("/catalog/retest/{question_id}")
    def catalog_retest_detail(question_id: RouteParam):
        path = replay / "selection.json"
        cases = json.loads(path.read_bytes()) if path.is_file() else []
        case = next((q for q in cases if q["id"] == question_id),None)
        if case is None:
            raise HTTPException(404,"本题未列入此次复测。")
        archive = get_archive("hb216-20261201")
        baseline_file = replay / "baseline_verdicts.json"
        baseline = json.loads(baseline_file.read_bytes()) if baseline_file.is_file() else {}
        rows = []
        for n, prompt in enumerate(case["turns"],1):
            path = replay / "answers" / f"{question_id}.{n}.json"
            row = {"prompt":prompt, "answer":None, "sources":[], "before":baseline.get(f"{question_id}.{n}")}
            if path.is_file():
                record = json.loads(path.read_bytes())
                result = record["result"]
                row.update(answer=result["answer"], warnings=result.get("warnings",[]))
                for s in result["sources"]:
                    paper = archive.documents.get(s["doc_id"])
                    if paper and paper.sha256 == s["pdf_sha256"] and 1 <= s["pdf_page"] <= paper.pages:
                        row["sources"].append(_evidence_link(archive,Citation(**s,label=s["id"])))
                grade_path = replay / "review" / path.name
                if grade_path.is_file():
                    grade = json.loads(grade_path.read_bytes())
                    row.update(score=grade["score"],note=grade["reason"])
            rows.append(row)
        return dict(scope=case["scope"], reasons=case["reasons"], turns=rows)

    @router.get("/runs")
    def list_runs() -> list[RunSummary]:
        # Only the evaluation archive directory is exposed by this router.
        current = archives / "current.txt"
        if current.is_file():
            run_ids = list(dict.fromkeys(current.read_text(encoding="utf-8").strip().splitlines()))
            if not run_ids or any(not re.fullmatch(ID, item) for item in run_ids):
                raise HTTPException(503, "当前评测批次编号无效。")
            runs = [get_archive(item) for item in run_ids]
        else:
            runs = [get_archive(path.stem) for path in archives.glob("*.json")]
        return [_summary(run) for run in sorted(runs, key=lambda run: (run.info.date, run.info.id), reverse=True)]

    @router.get("/runs/{run_id}")
    def run_summary(run_id: RouteParam) -> RunDetail:
        archive = get_archive(run_id)
        groups = {}
        for field in ("category", "split"):
            values = dict.fromkeys(getattr(q, field) for q in archive.questions)
            groups[field] = {value: _counts([q for q in archive.questions if getattr(q, field) == value],
                                            archive.info) for value in values}
        return RunDetail(**_summary(archive).model_dump(), by_category=groups["category"],
                         by_split=groups["split"], paired=_paired(archive))

    @router.get("/runs/{run_id}/questions")
    def list_questions(
        run_id: RouteParam, category: str | None = None, split: str | None = None, language: str | None = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        route_id: Annotated[str | None, Query(pattern=ID)] = None, outcome: Outcome | None = None,
        offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> QuestionPage:
        archive = get_archive(run_id)
        if route_id is not None and route_id not in {route.id for route in archive.info.routes}:
            raise HTTPException(422, "该评测批次没有此路线。")
        if outcome is not None and route_id is None:
            raise HTTPException(422, "按结果筛选时请同时指定路线。")
        search = q.strip().casefold() if q else ""
        matched = []
        for question in archive.questions:
            if category is not None and category != question.category:
                continue
            if split is not None and split != question.split:
                continue
            if language is not None and language != question.language:
                continue
            if search and not any(search in v.casefold() for v in [question.id, question.prompt, *(t.prompt for t in question.followups)]):
                continue
            if route_id is not None:
                chosen = question.answers.get(route_id)
                if chosen is None or (outcome is not None and _question_score(question, route_id, archive.info.scoring == "technical").outcome != outcome):
                    continue
            matched.append(question)
        items = [QuestionRow(**question.model_dump(include={"id", "category", "split", "language", "tags", "prompt"}),
                             answers={key: _question_score(question, key, archive.info.scoring == "technical") for key in question.answers})
                 for question in matched[offset:offset + limit]]
        return QuestionPage(items=items, total=len(matched), limit=limit, offset=offset)

    @router.get("/runs/{run_id}/questions/{question_id}")
    def question_detail(run_id: RouteParam, question_id: RouteParam) -> QuestionDetail:
        archive = get_archive(run_id)
        question = next((question for question in archive.questions if question.id == question_id), None)
        if question is None:
            raise HTTPException(404, "该批次未收录此题。")
        def detail(answer: Answer) -> AnswerDetail:
            return AnswerDetail(**_row(answer, archive.info.scoring == "technical").model_dump(), text=answer.text, answerability=answer.answerability,
                                     note=("当时的问答程序因原页定位失败，在生成正文前结束。本轮无正文可评。"
                                           if answer.stopped_before_answer else answer.review.note if answer.review else None),
                                     warnings=answer.warnings,
                                     citations=[_evidence_link(archive, source) for source in answer.citations],
                                     diagnostics=answer.diagnostics)

        def turn_detail(turn: Turn) -> TurnDetail:
            return TurnDetail(prompt=turn.prompt, reference_answer=turn.reference_answer,
                              references=[_evidence_link(archive, s) for s in turn.references],
                              answers={k: detail(a) for k, a in turn.answers.items()},
                              retries={k: detail(a) for k, a in turn.retries.items()})

        return QuestionDetail(**question.model_dump(include={"id", "category", "split", "language", "tags"}),
                              **turn_detail(question).model_dump(), followups=[turn_detail(t) for t in question.followups])

    @router.get("/runs/{run_id}/documents/{doc_id}/pdf", response_class=FileResponse)
    def frozen_pdf(run_id: RouteParam, doc_id: RouteParam, revision: Annotated[str, Query(pattern=SHA)]) -> Response:
        archive = get_archive(run_id)
        paper = archive.documents.get(doc_id)
        if paper is None:
            raise HTTPException(404, "该评测批次未登记此文献。")
        if revision != paper.sha256:
            raise HTTPException(409, "请求的文献版本与评测记录不一致。")
        collection = (pilot / archive.source_collection).resolve()
        path = (collection / (paper.relative_pdf or f"{doc_id}.pdf")).resolve()
        if not collection.is_relative_to(pilot.resolve()) or not path.is_relative_to(collection) or not path.is_file():
            raise HTTPException(404, "评测所用的原始 PDF 当前不可读取。")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != revision:
                raise HTTPException(409, "评测所用的原始 PDF 已变更。")
        return FileResponse(path, media_type="application/pdf", filename=f"{doc_id}.pdf",
                            content_disposition_type="inline")

    return router
