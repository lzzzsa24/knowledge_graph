"""Publish the paired benchmark to the local '评测与题库' page."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import os
from tempfile import NamedTemporaryFile

from grade_standard_benchmark import JUDGES, EFFORT, POINTS, cited_sources, collected_answer, parse_grades
from run_standard_benchmark import OUT, PILOT, ROOT, LANES, RUN_ID, STEMS, RUBRICS, load_inputs, paired, read, sha
from scripts.publish_legacy_evaluations import publish
from web.evaluations import Answer, Archive, Citation, Diagnostics, Page, Question, Review
from summary import context_pages


SUITE = "hybrid-bonding-standard"
STATIC = ROOT / "web/static/evaluation"
SOURCE_COLLECTION = "collection"


def load_grades(output=OUT):
    recorded = defaultdict(dict)
    for judge in JUDGES:
        for file in sorted((output / "grades").glob(f"*/{judge}/result.json")):
            packet = read(file.with_name("input.json"))
            if (packet["model"], packet["effort"]) != (JUDGES[judge], EFFORT):
                raise ValueError(f"评阅设置与本批协议不同：{file}")
            for item in parse_grades(file.read_text(encoding="utf-8"), packet["keys"]):
                binding = packet["keys"][item["id"]]
                key = binding["question"], binding["lane"]
                if judge in recorded[key]:
                    raise ValueError(f"评分重复：{key} {judge}")
                recorded[key][judge] = (binding["answer_sha256"], item)
    return recorded


def review_answer(grades, answer_hash, ident, lane):
    if set(grades) != set(JUDGES):
        return None, {}
    points, citations, blocks = {}, {}, []
    for judge in JUDGES:
        digest, grade = grades[judge]
        if digest != answer_hash:
            raise ValueError(f"评分与答卷指纹不同：{ident} {lane} {judge}")
        values = {point: grade[point]["score"] for point in POINTS}
        points[judge] = values
        details = " ".join(f"{point} {values[point]:g}，{grade[point]['reason']}" for point in POINTS)
        text = f"{judge} {sum(values.values()):g}/4。{details}"
        if citation := grade.get("citation"):
            citations[judge] = citation["status"]
            text += f" 引用{citation['status']}。{citation['reason']}"
        blocks.append(text)
    score = sum(sum(values.values()) for values in points.values()) / len(JUDGES)
    different = sum(len({values[p] for values in points.values()}) > 1 for p in POINTS)
    note = f"技术分 {score:g}/4（双评均值）。" + " ".join(blocks)
    citation_state = None
    if citations:
        distinct = set(citations.values())
        citation_state = next(iter(distinct)) if len(distinct) == 1 else "双评分歧"
    supported = {"支持": "supported", "部分支持": "insufficient", "无可核引文": "insufficient"}.get(citation_state)
    verdict = "complete" if score == 4 else "partial" if score else "failed"
    return Review(content=verdict, note=note, citation_support=supported), {
        "score": score, "disagreements": different, "citation": citation_state,
        "totals": {judge: sum(values.values()) for judge, values in points.items()},
    }


def make_answer(item, scope, scores):
    if item is None:
        return Answer(status="pending"), {}
    row, answer_hash = item
    if row["status"] == "error":
        return Answer(status="error", text=row["error"], elapsed_seconds=row["seconds"]), {}
    if row["status"] != "answered":
        raise ValueError(f"未知答卷状态：{row['id']} {row['lane']} {row['status']}")
    result = row["result"]
    citations = [Citation(doc_id=ref["doc_id"], pdf_page=ref["pdf_page"], label=ref["id"],
                          verified_quote=ref.get("verified_quote")) for ref in cited_sources(row)]
    candidates, _ = context_pages(row)
    candidates = {(doc, n) for doc, n in candidates if doc in scope and 1 <= n <= scope[doc]["pages"]}
    calls = row["trace"]["calls"]
    usage = [call["usage"] for call in calls if call.get("usage")]
    diagnostics = Diagnostics(
        candidate_pages=[Page(doc_id=doc, pdf_page=page) for doc, page in sorted(candidates)],
        model_calls=len(calls), calls_without_usage=len(calls) - len(usage),
        **{k: sum(v.get(k, 0) for v in usage) if usage else None
           for k in ("input_tokens", "cached_input_tokens", "output_tokens")},
    )
    review, metrics = review_answer(scores, answer_hash, row["id"], row["lane"])
    return Answer(status="answered", text=result["answer"], elapsed_seconds=row["seconds"], citations=citations,
                  review=review, diagnostics=diagnostics if row["trace"].get("context_recorded", True) else None,
                  warnings=result.get("warnings", []),
                  answerability=result.get("answerability")), metrics


def summarize(items, count):
    citations = Counter(value["citation"] for value in items if value.get("citation"))
    return {
        "planned": count,
        "graded": len(items),
        "score": sum(value["score"] for value in items),
        "max_score": len(items) * len(POINTS),
        "disagreements": sum(value["disagreements"] for value in items),
        "judge_totals": {j: sum(value["totals"][j] for value in items) for j in JUDGES},
        "citations": dict(citations),
    }


def build(partial=False, *, revision=None, revision_id=None):
    questions, rubrics = load_inputs()
    lock = read(OUT / "run_lock.json")
    if any(sha(path) != lock["files"][path.relative_to(ROOT).as_posix()] for path in (STEMS, RUBRICS)):
        raise ValueError("题库版本与启动测试时不同")
    scope_file = ROOT / lock["source_scope_file"]
    scope = read(scope_file)
    grading = load_grades()
    retested = []
    if revision is not None:
        retested = read(revision / "run_lock.json")["retested_questions"]
        added = load_grades(revision)
        if (set(added) != {(ident, "demo") for ident in retested}
                or set(added) & set(grading) or not revision_id):
            raise ValueError("补评范围与原先未评分的答卷不一致")
        grading.update(added)
    catalog = {row["doc_id"]: row for row in read(PILOT / "catalog/papers.json")}
    collection = PILOT / SOURCE_COLLECTION
    documents = {doc: {**row, "relative_pdf": (ROOT / catalog[doc]["local_path"]).relative_to(collection).as_posix()}
                 for doc, row in scope.items()}
    items, counts, pairs = [], defaultdict(list), Counter()
    category_pairs = defaultdict(list)
    missing = Counter()
    for q in questions:
        ident, category = q["id"], q["类别"]
        answers, metrics = {}, {}
        for lane in LANES:
            found = collected_answer(ident, lane)
            if lane == "demo" and ident in retested:
                found = collected_answer(ident, lane, revision)
                if not found or found[0]["status"] != "answered":
                    raise ValueError(f"缺少复测答卷：{ident}")
            if found and found[0]["prompt"] != q["题面"]:
                raise ValueError(f"题面与落盘答卷不一致：{ident} {lane}")
            result, stats = make_answer(found, scope, grading.get((ident, lane), {}))
            if result.status == "pending":
                missing["尚未答题"] += 1
            elif result.status == "answered" and not result.stopped_before_answer and not stats:
                missing["尚未双评"] += 1
            if stats:
                counts[lane, None].append(stats)
                counts[lane, category].append(stats)
                metrics[lane] = stats["score"]
            answers[lane] = result
        if len(metrics) == len(LANES):
            delta = metrics[LANES[1]] - metrics[LANES[0]]
            pairs[LANES[1] if delta > 0 else LANES[0] if delta < 0 else "equal"] += 1
            category_pairs[category].append(delta)
        reference = rubrics[ident]
        rule_notes = "\n".join(" · ".join(rule) for rule in reference["评分"])
        links = "\n".join(f"{ref['locator']} {ref['url']}" for ref in reference.get("来源定位", []))
        displayed_ref = "\n\n".join(x for x in (reference["参考答案"], rule_notes, links) if x)
        items.append(Question(id=ident, prompt=q["题面"], category=category, split="standard",
                              language="zh", tags=[q["标题"]], reference_answer=displayed_ref, answers=answers))
    if missing and not partial:
        raise ValueError(f"尚未达到全量发布条件：{dict(missing)}")
    if not counts and partial:
        raise ValueError("尚无可发布的双评答卷")
    timestamp = datetime.now().astimezone()
    stage_prefix = f"{RUN_ID}-partial-"
    run_id = f"{stage_prefix}{timestamp:%Y%m%d%H%M%S}" if partial else RUN_ID
    label = "混合键合通用基准 256 题"
    published_date = "2026-12-05"
    if revision is not None:
        run_id = revision_id
        label += f" · 自建补测 {len(retested)} 题"
        completed = max(p.stat().st_mtime for p in (revision / "grades").glob("*/*/result.json"))
        published_date = datetime.fromtimestamp(completed).astimezone().date().isoformat()
    if partial:
        label += f" · 阶段结果 {timestamp:%H:%M}"
    archive = Archive(info={
        "id": run_id, "label": label, "date": published_date,
        "retest_of": RUN_ID if revision else None, "retested_questions": retested,
        "suite_id": SUITE, "suite_version": lock["edition"],
        "subset": "全部四类", "corpus_sha256": sha(scope_file), "corpus_documents": len(scope),
        "corpus_pages": sum(row["pages"] for row in scope.values()), "native_generation": lock["generation"],
        "scoring": "technical",
        "routes": [{"id": lane, "label": lock["routes"][lane], "backend": lock["routes"][lane],
                    "model": lock["model"], "effort": lock["effort"]} for lane in LANES],
    }, questions=items, documents=documents, source_collection=SOURCE_COLLECTION)
    category_counts = Counter(q["类别"] for q in questions)
    summary = {
        "run_id": run_id, "partial": partial, "models": JUDGES, "grade_effort": EFFORT, "missing": dict(missing),
        "routes": {lane: summarize(counts[lane, None], len(items)) for lane in LANES},
        "by_category": {category: {lane: summarize(counts[lane, category], size) for lane in LANES}
                        for category, size in category_counts.items()},
        "paired": {"total": sum(pairs.values()), **dict(pairs)},
        "paired_by_category": {category: {"count": len(deltas), "delta": sum(deltas)}
                               for category, deltas in category_pairs.items()},
        "retrieval_scope": lock["retrieval_scope"],
    }
    return archive, summary


def publish_results(archive, summary):
    asset = STATIC / f"{archive.info.id}-scores.json"
    path, = publish(PILOT, [archive])
    paired.product_run.save(asset, summary)
    current = path.parent / "current.txt"
    previous = current.read_text(encoding="utf-8").splitlines() if current.exists() else []
    entries = [archive.info.id, *(x for x in previous if x and x != archive.info.id and not x.startswith(f"{RUN_ID}-partial-"))]
    with NamedTemporaryFile(dir=current.parent, suffix=".tmp", delete=False) as stream:
        stream.write(("\n".join(entries) + "\n").encode("utf-8"))
    os.replace(stream.name, current)
    print(path, summary["routes"], summary["missing"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--partial", action="store_true", help="Publish a clearly labelled checkpoint")
    publish_results(*build(parser.parse_args().partial))


if __name__ == "__main__":
    main()
