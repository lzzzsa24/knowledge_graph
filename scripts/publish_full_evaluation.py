"""Publish the completed December 1 evaluation to the local read-only QA page."""

import json
import os
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from scripts.publish_legacy_evaluations import PILOT, digest, publish
from web.evaluations import Answer, Archive, Citation, Diagnostics, Page, Question, Reference, Review, Turn


RUN = "hb216-20261201"
BANK = PILOT / "evaluation/private/hb_216_20261201"
LANES = {"demo": "自建 RAG", "native": "RAG-Anything mix"}


def read(path):
    return json.loads(path.read_bytes())


def reference(key, number):
    if "turns" in key:
        turn = key["turns"][number - 1]
        evidence = [key["evidence"][i] for i in turn["evidence"]]
        expected = turn["expected"]
    elif "reference_answer" in key:
        expected = key["reference_answer"] if number == 1 else key["clarification"]["expected"]
        evidence = [dict(doc_id=r["doc_id"], pdf_page=a["pdf_page"], anchor=a["quote"])
                    for r in key.get("roles", []) if "doc_id" in r for a in r["anchors"]]
    else:
        expected, evidence = key["expected"], key["evidence"]
    return expected, [Reference.model_validate(e) for e in evidence]


def load_answer(lane, question_id, number, prompt, diagnostics, role_score, *, retry=False, bank=BANK):
    filename = f"{question_id}.{number}.json"
    data = (bank / ("recovery" if retry else "results") / lane / filename).read_bytes()
    record = json.loads(data)
    if (record["id"], record["turn"], record["lane"], record["prompt"]) != (question_id, number, lane, prompt):
        raise ValueError(f"答卷与题本不同：{filename} {lane}")
    if record["status"] == "error":
        return Answer(status="error", elapsed_seconds=record["seconds"], text=record["error"])
    if record["status"] != "answered":
        raise ValueError(f"未知答卷状态：{filename} {lane}")
    review = read(bank / ("recovery_review" if retry else "review") / lane / filename)
    if review["source_sha256"] != sha256(data).hexdigest():
        raise ValueError(f"评分与答卷版本不同：{filename} {lane}")
    score, maximum = review["content"], review["max_content"]
    verdict = "complete" if score == maximum else "partial" if score else "failed"
    note = f"技术分 {score}/{maximum}。{review['reason']}"
    if role_score and not retry and number == 1:
        note += f" 跨文献取证确认 {len(role_score['confirmed_roles'])}/{role_score['role_count']} 项。{role_score['basis']}"
    result = record["result"]
    pages, used = diagnostics(record)
    citations = [Citation(doc_id=s["doc_id"], pdf_page=s["pdf_page"], label=s["id"], verified_quote=s.get("verified_quote"))
                 for s in result["sources"] if s["id"] in used]
    calls = record["trace"]["calls"]
    usage = [c["usage"] for c in calls if c.get("usage")]
    return Answer(status="answered", text=result["answer"], answerability=result.get("answerability"),
                  review=Review(content=verdict, note=note), elapsed_seconds=record["seconds"], citations=citations,
                  diagnostics=Diagnostics(candidate_pages=[Page(doc_id=d, pdf_page=n) for d, n in sorted(pages)],
                                          model_calls=len(calls), calls_without_usage=len(calls) - len(usage),
                                          **{k: sum(u.get(k, 0) for u in usage) if usage else None
                                             for k in ("input_tokens", "cached_input_tokens", "output_tokens")}))


def build():
    # Reuse the frozen evaluation's own rules for identifying actual model inputs and cited labels.
    sys.path.insert(0, str(BANK))
    try:
        from summary import context_pages, ids_used
    finally:
        sys.path.pop(0)

    def diagnostics(record):
        return context_pages(record)[0], ids_used(record["result"]["answer"])

    lock = read(BANK / "run_lock.json")
    for filename, expected in lock["bank"].items():
        if digest(BANK / filename) != expected:
            raise ValueError(f"题本或语料清单版本不同：{filename}")
    documents = read(BANK / "scope.json")
    catalog = {p["doc_id"]: p for p in read(PILOT / "catalog/papers.json")}
    collection = (PILOT / "collection").resolve()
    for doc_id, paper in documents.items():
        path = (PILOT.parent / catalog[doc_id]["local_path"]).resolve()
        paper["relative_pdf"] = path.relative_to(collection).as_posix()
        if digest(path) != paper["sha256"]:
            raise ValueError(f"原页文件已改变：{doc_id}")

    grading = read(BANK / "grading_key.json")
    roles = {(r["id"], r["lane"]): r for r in read(BANK / "不点名跨篇取证裁定.json")}
    questions = []
    for q in read(BANK / "questions.json"):
        key = grading[q["id"]]
        turns = []
        for n, prompt in enumerate(q["turns"], 1):
            expected, refs = reference(key, n)
            answers, retries = {}, {}
            for lane in LANES:
                args = (lane, q["id"], n, prompt, diagnostics, roles.get((q["id"], lane)))
                answers[lane] = load_answer(*args)
                if answers[lane].status == "error" and (BANK / "recovery" / lane / f"{q['id']}.{n}.json").is_file():
                    retries[lane] = load_answer(*args, retry=True)
            turns.append(Turn(prompt=prompt, reference_answer=expected, references=refs, answers=answers, retries=retries))
        questions.append(Question(**turns[0].model_dump(), followups=turns[1:], id=q["id"], split=q["group"],
                                  language=key.get("language", "zh"), category=key.get("ability") or key.get("type") or "工程应用",
                                  tags=[key.get("domain") or key["topic"]]))
    return Archive(info=dict(id=RUN, label="216 篇全库问答对照", date="2026-12-01", suite_id="hb216",
                             suite_version="20261201", subset="全部六组", corpus_sha256=lock["bank"]["scope.json"],
                             corpus_documents=len(documents), corpus_pages=sum(p["pages"] for p in documents.values()),
                             native_generation=lock["generation"], scoring="technical",
                             routes=[dict(id=k, label=v, backend=v, model=lock["model"], effort=lock["effort"]) for k, v in LANES.items()]),
                   questions=questions, documents=documents, source_collection="collection")


if __name__ == "__main__":
    archive_path, = publish(PILOT, [build()])
    with NamedTemporaryFile(dir=archive_path.parent, suffix=".tmp", delete=False) as stream:
        stream.write((RUN + "\n").encode())
    os.replace(stream.name, archive_path.parent / "current.txt")
    print(archive_path)
