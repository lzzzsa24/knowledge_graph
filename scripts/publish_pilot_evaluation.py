"""Publish the audited 30-question paired pilot to the local comparison page."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from scripts.publish_full_evaluation import BANK, LANES, read, reference
from scripts.publish_legacy_evaluations import PILOT, digest, publish
from web.evaluations import Answer, Archive, Citation, Diagnostics, Page, Question, Reference, Review, Turn, _paired, _summary


ROOT = PILOT.parent
SUITE = ROOT / "evaluation/hybrid-bonding-qa-v1"
VERDICTS = ("failed", "partial", "complete")
SECTIONS = ("专业开放问答", "基础原理与工程问题", "给定论文的技术问答")
CITATION_NOTES = {
    "all": "核心判断均有原页支撑。",
    "some": "原页支撑部分核心判断。",
    "none": "核心判断缺少实际引用支撑。",
    "unknown": "引用支撑待核。",
    "na": "本轮无需文献引用。",
}


def reference_material(rule, prior, number):
    required = "必答要点\n" + "\n".join(f"• {point}" for point in rule["required"])
    optional = rule.get("optional", [])
    if optional:
        required += "\n\n可选补充\n" + "\n".join(f"• {point}" for point in optional)
    if rule.get("example_path"):
        required += "\n\n可接受答法\n" + rule["example_path"]
    references = reference(prior, number)[1] if prior else []
    evidence = rule.get("evidence_rule")
    if evidence:
        known = {(r.doc_id, r.pdf_page): r for r in references}
        doc = evidence["doc_id"]
        references = [known.get((doc, page)) or Reference(doc_id=doc, pdf_page=page)
                      for page in evidence["sufficient_any_pdf_page"]]
    return required, references


def archived_answer(batch, qid, lane, prompt, number, grade, adjudication, context_pages, cited_labels):
    index = number - 1
    raw = (batch / "answers" / lane / f"{qid}.{number}.json").read_bytes()
    if sha256(raw).hexdigest() != grade["answer_sha256"][lane][index]:
        raise ValueError(f"答卷与复核记录不一致 {qid} {lane} 第 {number} 轮")
    row = json.loads(raw)
    if (row["id"], row["lane"], row["turn"], row["prompt"], row["status"]) != (qid, lane, number, prompt, "answered"):
        raise ValueError(f"答卷与冻结题面不一致 {qid} {lane} 第 {number} 轮")

    consensus = grade["consensus"][lane]
    score = consensus["scores"][index]
    if adjudication and adjudication["before"][lane] != consensus["scores"]:
        raise ValueError(f"技术复核与原评分不一致 {qid} {lane}")
    if score is None and adjudication:
        score = adjudication["after"][lane][index]
        reason = "第三次盲评。" + adjudication["third_assessment"][lane][index]["reason"]
    else:
        reason = grade["opinions"][0]["results"][lane]["turns"][index]["reason"]
    if score not in (0, 1, 2):
        raise ValueError(f"技术评分缺少最终结果 {qid} {lane} 第 {number} 轮")
    support = consensus["citations"][index]
    note = f"技术分 {score}/2。{reason} {CITATION_NOTES[support]}"
    if consensus["coverage"] and number == 1:
        coverage = consensus["coverage"]
        note += f" 跨研究证据确认 {coverage.count(True)}/{len(coverage)} 项。"

    result = row["result"]
    used = cited_labels(result["answer"])
    sources = [Citation(doc_id=s["doc_id"], pdf_page=s["pdf_page"], label=s["id"], verified_quote=s.get("verified_quote"))
               for s in result["sources"] if s["id"] in used]
    pages, _ = context_pages(row)
    calls = row["trace"]["calls"]
    usage = [c["usage"] for c in calls if c.get("usage")]
    return Answer(status="answered", text=result["answer"], elapsed_seconds=row["seconds"], citations=sources,
                  answerability=result.get("answerability"), warnings=result.get("warnings", []),
                  review=Review(content=VERDICTS[score], note=note,
                                citation_support={"all": "supported", "some": "insufficient", "none": "insufficient"}.get(support)),
                  diagnostics=Diagnostics(candidate_pages=[Page(doc_id=d, pdf_page=p) for d, p in sorted(pages)],
                                          model_calls=len(calls), calls_without_usage=len(calls) - len(usage),
                                          **{k: sum(u.get(k, 0) for u in usage) if usage else None
                                             for k in ("input_tokens", "cached_input_tokens", "output_tokens")}))


def build():
    sys.path[:0] = [str(SUITE), str(BANK)]
    try:
        from review import cited_labels
        from summary import context_pages
    finally:
        del sys.path[:2]

    bank_path = SUITE / "bank.json"
    bank = read(bank_path)
    edition = bank["edition"]
    batch = PILOT / "evaluation/private" / f"hybrid_bonding_qa_{edition}_paired"
    lock = read(batch / "run_lock.json")
    scope_path, rubric_path = ROOT / bank["scope_path"], SUITE / bank["review_file"]
    for path in (bank_path, scope_path, rubric_path):
        if digest(path) != lock["files"][str(path.relative_to(ROOT))]:
            raise ValueError(f"冻结输入已改变 {path.name}")
    documents = read(scope_path)
    collection = (PILOT / "collection").resolve()
    catalog = {p["doc_id"]: p["local_path"] for p in read(PILOT / "catalog/papers.json")}
    for doc, paper in documents.items():
        path = (ROOT / catalog[doc]).resolve()
        paper["relative_pdf"] = path.relative_to(collection).as_posix()
        if digest(path) != paper["sha256"]:
            raise ValueError(f"原页文件已改变 {doc}")

    rubric = read(rubric_path)["items"]
    older_references = read(BANK / "grading_key.json")
    checked = read(batch / "audit-pilot-adjudication.json")
    selected = set(lock["pilot_ids"])
    questions = []
    for q in bank["questions"]:
        qid = q["id"]
        if qid not in selected:
            continue
        grade = read(batch / "grades" / f"{qid}.json")
        if grade["edition"] != edition:
            raise ValueError(f"评分版本不一致 {qid}")
        turns = []
        for number, prompt in enumerate(q["turns"], 1):
            points, refs = reference_material(rubric[qid]["turns"][number - 1], older_references.get(qid), number)
            turns.append(Turn(prompt=prompt, reference_answer=points, references=refs,
                              answers={lane: archived_answer(batch, qid, lane, prompt, number, grade,
                                                             checked["deliberations"].get(qid), context_pages, cited_labels)
                                       for lane in LANES}))
        language = older_references.get(qid, {}).get("language", "zh")
        questions.append(Question(**turns[0].model_dump(), followups=turns[1:], id=qid, category=q["section"],
                                  split="首轮试跑", language=language, tags=[q["ability"], q["subject"]]))

    questions.sort(key=lambda question: SECTIONS.index(question.category))
    date = edition.split(".")[0]
    archive = Archive(info=dict(id=f"hb216-pilot30-{date.replace('-', '')}", label="首轮试跑", date=date,
                                suite_id=bank["version"], suite_version=edition, subset="首轮试跑",
                                corpus_sha256=bank["scope_file_sha256"],
                                corpus_documents=len(documents), corpus_pages=sum(p["pages"] for p in documents.values()),
                                native_generation=lock["generation"], scoring="technical",
                                routes=[dict(id=k, label=v, backend=v, model=lock["model"], effort=lock["effort"])
                                        for k, v in LANES.items()]), questions=questions, documents=documents,
                      source_collection="collection")
    summary, paired = _summary(archive), _paired(archive)
    expected = checked["totals"]
    if (summary.question_count, summary.turn_count, paired.comparable) != (30, 38, 30) or any(
        summary.totals[lane].complete != expected[lane]["complete"] for lane in LANES
    ):
        raise ValueError("发布档案与复核汇总不一致")
    for published, recorded in (("both_pass", "both_complete"), ("left_only", "demo_only_complete"),
                                ("right_only", "native_only_complete"), ("neither_pass", "neither_complete")):
        if getattr(paired, published) != checked["paired"].get(recorded, 0):
            raise ValueError("发布档案与同题配对复核不一致")
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true", help="Use the pilot as the current webpage run")
    args = parser.parse_args()
    archive = build()
    path, = publish(PILOT, [archive])
    if args.activate:
        current = path.parent / "current.txt"
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            stream.write((archive.info.id + "\n").encode())
        temporary = Path(stream.name)
        try:
            temporary.replace(current)
        finally:
            temporary.unlink(missing_ok=True)
    print(path)


if __name__ == "__main__":
    main()
