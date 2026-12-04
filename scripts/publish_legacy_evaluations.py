"""Convert saved November 22 QA answers to the web evaluation archive format."""

import argparse
from datetime import date
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from web.evaluations import (Answer, Archive, Citation, Diagnostics, EvaluationRoute, Page, Paper,
                             Question, Reference, Review, RunInfo)


PILOT = Path(__file__).resolve().parents[1] / "pilot"
BASE = Path("benchmarks/rag_formal_evaluation")
HISTORY = BASE / "architecture60_20261122"
SCOPE = BASE / "small_20261122/scope.json"
COLLECTION = BASE / "small_20261122/pilot/collection"


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def convert_answer(record: dict, score: int, strict: bool, note: str | None = None) -> Answer:
    result = record.get("result") or {}
    text = result.get("answer")
    if not text or record.get("error"):
        return Answer(status="error", elapsed_seconds=record.get("seconds"))
    used = set(re.findall(r"\[(S\d+)\]", text, re.I))
    sources = result.get("sources", [])
    citations = [Citation(label=source["id"], doc_id=source["doc_id"], pdf_page=source["pdf_page"],
                          verified_quote=source.get("verified_quote")) for source in sources if source["id"] in used]
    trace = record.get("trace") or {}
    candidates = ([(doc_id, page) for _, doc_id, page in trace["pages"]] if "pages" in trace else
                  [(source["doc_id"], source["pdf_page"]) for source in sources])
    calls = trace.get("calls", [])
    usage = [call["usage"] for call in calls if call.get("usage")]
    totals = {key: sum(item.get(key, 0) for item in usage) if usage else None
              for key in ("input_tokens", "cached_input_tokens", "output_tokens")}
    support = ("supported" if strict else "insufficient") if score == 2 else None
    return Answer(status="answered", text=text, answerability=result.get("answerability"),
                  elapsed_seconds=record.get("seconds"), citations=citations,
                  review=Review(content=("failed", "partial", "complete")[score], citation_support=support, note=note),
                  diagnostics=Diagnostics(candidate_pages=[Page(doc_id=doc_id, pdf_page=page)
                                                           for doc_id, page in dict.fromkeys(candidates)],
                                          model_calls=len(calls), image_inputs=sum(c.get("image_count", 0) for c in calls),
                                          calls_without_usage=len(calls) - len(usage), **totals))


def build_archives(pilot: Path) -> list[Archive]:
    history = pilot / HISTORY
    lock = read(history / "lock.json")
    for filename, expected in lock["files"].items():
        if digest(history / filename) != expected:
            raise ValueError(f"冻结文件已变更。{filename}")
    scope_sha = digest(pilot / SCOPE)
    if scope_sha != lock["scope_sha256"]:
        raise ValueError("冻结语料清单已变更。")
    documents = {doc_id: Paper.model_validate(paper) for doc_id, paper in read(pilot / SCOPE)["documents"].items()}
    gold = {item["id"]: item for item in read(history / "gold.json")}
    prompts = {item["id"]: item["question"] for item in read(history / "questions.json")}
    grades = read(history / "grades.json")
    mix = history / "mix_repeat"
    mix_reviews = read(mix / "judgments.json")
    cross = history / "cross_paper_retest"
    final_cross = read(cross / "final_answers.json")
    cross_reviews = read(cross / "review.json")

    def question(question_id: str, answers: dict[str, Answer]) -> Question:
        reference = gold[question_id]
        for page in reference["references"]:
            if page["revision"] != documents[page["doc_id"]].sha256:
                raise ValueError(f"评分引用的原文版本不一致。{question_id}")
        return Question(id=question_id, prompt=prompts[question_id], category=reference["category"],
                        language="zh", split="regression" if question_id.startswith("N") else "development",
                        reference_answer=reference["facts"], answers=answers,
                        references=[Reference(doc_id=page["doc_id"], pdf_page=page["page"], anchor=page.get("anchor"))
                                    for page in reference["references"]])

    def converted(path: Path, question_id: str, score: int, strict: int, note: str | None = None) -> Answer:
        record = read(path)
        if record["id"] != question_id or record["question"] != prompts[question_id]:
            raise ValueError(f"答卷题号或题干与冻结题库不一致。{path.name}")
        if strict not in (0, 1) or score not in (0, 1, 2) or strict and score != 2:
            raise ValueError(f"答卷评分不一致。{path.name}")
        return convert_answer(record, score, bool(strict), note)

    def info(id_: str, label: str, subset: str, routes: list[EvaluationRoute]) -> RunInfo:
        return RunInfo(id=id_, label=label, date=date(2026, 11, 22), suite_id="architecture60",
                       suite_version="20261122", subset=subset, corpus_sha256=scope_sha,
                       corpus_documents=len(documents), corpus_pages=sum(paper.pages for paper in documents.values()),
                       native_generation=lock["generation"], routes=routes)

    demo = EvaluationRoute(id="demo", label="自建检索", backend="library", model="gpt-6.2-sol", effort="high")
    native = EvaluationRoute(id="native", label="RAG-Anything", backend="native/mix", model="gpt-6.2-sol", effort="high")
    paired, mix_items, cross_items = [], [], []
    for question_id in prompts:
        answers = {}
        for route in (demo, native):
            key = sha256(f"pair-audit-614:{route.id}:{question_id}".encode()).hexdigest()[:8]
            answers[route.id] = converted(history / route.id / f"{question_id}.json", question_id, *grades[key])
        paired.append(question(question_id, answers))
        mix_items.append(question(question_id, {native.id: converted(
            mix / "answers" / f"{question_id}.json", question_id, *mix_reviews[question_id])}))
        if question_id in final_cross:
            review = cross_reviews[question_id]
            score = {"完整": 2, "部分": 1, "失败": 0}[review["grade"]]
            cross_items.append(question(question_id, {native.id: converted(
                cross / final_cross[question_id], question_id, score, review["strict"], review["note"])}))

    if (len(paired), len(mix_items), len(cross_items)) != (60, 60, 10):
        raise ValueError("历史答卷覆盖不完整。")

    def archive(metadata: RunInfo, questions: list[Question]) -> Archive:
        used = {page.doc_id for question in questions for page in question.references}
        for question in questions:
            for answer in question.answers.values():
                used.update(citation.doc_id for citation in answer.citations)
                if answer.diagnostics:
                    used.update(page.doc_id for page in answer.diagnostics.candidate_pages)
        return Archive(info=metadata, source_collection=COLLECTION.as_posix(), questions=questions,
                       documents={doc_id: documents[doc_id] for doc_id in sorted(used)})

    archives = [archive(info("architecture60-20261122", "两套架构 60 题配对实测", "24 道回归题与 36 道新增题", [demo, native]), paired),
                archive(info("architecture60-cross-retest", "RAG-Anything 跨文献专项复测", "原 60 题中的 10 道跨文献题", [native]), cross_items),
                archive(info("architecture60-mix-repeat", "RAG-Anything 原生 mix 全量复测", "原 60 题全量复测", [native]), mix_items)]
    verified = {doc_id: paper for run in archives for doc_id, paper in run.documents.items()}
    for doc_id, paper in verified.items():
        if digest(pilot / COLLECTION / f"{doc_id}.pdf") != paper.sha256:
            raise ValueError(f"冻结 PDF 已变更。{doc_id}")
    return archives


def publish(pilot: Path, archives: list[Archive]) -> list[Path]:
    output = pilot / "evaluation/published"
    output.mkdir(parents=True, exist_ok=True)
    files = {output / f"{archive.info.id}.json": (archive.model_dump_json(indent=2) + "\n").encode("utf-8")
             for archive in archives}
    for path, data in files.items():
        if path.exists() and Archive.model_validate_json(path.read_bytes()) != Archive.model_validate_json(data):
            raise FileExistsError(f"批次已发布且内容不同，请使用新批次编号。{path.name}")
    for path, data in files.items():
        if path.exists():
            continue
        with NamedTemporaryFile(dir=output, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        try:
            # Hard-link publication fails atomically if another publisher won the race.
            path.hardlink_to(temporary)
        except FileExistsError:
            if path.read_bytes() != data:
                raise
        finally:
            temporary.unlink()
    return list(files)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, default=PILOT)
    args = parser.parse_args()
    for path in publish(args.pilot, build_archives(args.pilot)):
        print(path)


if __name__ == "__main__":
    main()
