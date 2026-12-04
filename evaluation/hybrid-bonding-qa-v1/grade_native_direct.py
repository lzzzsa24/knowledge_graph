"""Compare the direct mix replay with the frozen application answers."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from importlib.util import module_from_spec, spec_from_file_location
import base64
import json
import random
import re
import time
from uuid import uuid4

from native_direct import BASE, HERE, OUT, paired, read, save, sha, inputs
from kg_pilot import codex_subscription

spec = spec_from_file_location("paired_rubric", HERE / "review.py")
rubric = module_from_spec(spec)
spec.loader.exec_module(rubric)

LANES = ("application", "direct")
CITATION_STATES = {"all", "some", "none", "unknown", "na"}
REFERENCE = re.compile(r"\[(?:\^)?(\d+(?:\s*[,，;；]\s*\d+)*)\]")
LOCATOR = re.compile(r"\bKGREF\d+\b")


def direct_turn(review, row, images):
    """Resolve only references emitted by upstream against that query's refs."""
    refs = row["retrievals"][-1]["references"]
    by_label = {ref["label"]: ref for ref in refs}
    by_locator = {ref["locator"]: ref for ref in refs}
    answer = row["answer"]
    used = dict.fromkeys(n for group in REFERENCE.findall(answer) for n in re.findall(r"\d+", group))
    from_locator = [by_locator[name] for name in dict.fromkeys(LOCATOR.findall(answer)) if name in by_locator]
    chosen = {label: by_label[label] for label in used if label in by_label}
    for ref in from_locator:
        chosen[ref["label"]] = ref
    pages = []
    missing = set(used) - by_label.keys()
    missing.update(name for name in LOCATOR.findall(answer) if name not in by_locator)
    for label, ref in chosen.items():
        if "doc_id" not in ref:
            missing.add(label)
            continue
        doc = ref["doc_id"]
        meta = review.scope[doc]
        for n in range(ref["start_page"], ref["end_page"] + 1):
            if not 1 <= n <= meta["pages"]:
                raise ValueError(f"Invalid physical source page for {row['id']}: {doc} {n}")
            text, image = review.page(doc, n, ref["visual"])
            entry = dict(label=f"{row['turn']}:{label}", doc_id=doc, page=n, title=meta["title"],
                         original_text=text)
            if image:
                image_id = rubric.sha256(image).hexdigest()[:16]
                images[image_id] = image
                entry["image_id"] = image_id
            pages.append(entry)
    return dict(answer=answer, cited_pages=pages, unlocated_labels=sorted(missing))


def make_cases(questions, review):
    cases, keys, images = [], {}, {}
    for question in questions:
        qid = question["id"]
        pairs = {}
        for lane in LANES:
            token = uuid4().hex[:12]
            if lane == "direct":
                turns = [direct_turn(review, read(OUT / "answers" / f"{qid}.{i}.json"), images)
                         for i in range(1, len(question["turns"]) + 1)]
                candidate = dict(token=token, turns=turns)
            else:
                rows = [read(BASE / "answers/native" / f"{qid}.{i}.json")
                        for i in range(1, len(question["turns"]) + 1)]
                candidate = review.candidate(token, rows, images)
            pairs[lane] = candidate
        order = list(pairs.values())
        random.SystemRandom().shuffle(order)
        cases.append(dict(case=qid, questions=question["turns"], rubric=review.rules[qid], candidates=order))
        keys[qid] = pairs
    return cases, keys, images


def judge(cases, keys, images, protocol, call_name, reverse=False):
    if reverse:
        cases = [{**case, "candidates": case["candidates"][::-1]} for case in cases]
    policy = rubric.POLICY + (
        '\n这次输入是 cases 数组。逐题按各自 criteria 和原页独立评阅。'
        '图像用 image_id 引用。数字或 S 编号都是答卷自己的引用标识。'
        '引用支撑仅判断实际列出的 cited_pages。没有实质可评引用时填 none，允许澄清且无需文献时可填 na。'
        '输出 {"cases":[{"case":"题号","candidates":[原要求的候选评阅对象]}]}。'
    )
    body = [dict(type="text", text=json.dumps(dict(cases=cases), ensure_ascii=False))]
    for tag, image in images.items():
        url = "data:image/png;base64," + base64.b64encode(image).decode("ascii")
        body.extend((dict(type="text", text=f"原页图像 {tag}"), dict(type="image_url", image_url={"url": url})))
    messages = [dict(role="system", content=policy), dict(role="user", content=body)]
    folder = OUT / "grading_calls" / f"{call_name}-{uuid4().hex[:8]}"
    answer, usage, _ = codex_subscription.run_subscription(
        messages, folder, OUT / "grading_images", model=protocol["model"], effort=protocol["effort"],
        supports_websockets=False)
    payload = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip(), flags=re.I))
    by_case = {row["case"]: row["candidates"] for row in payload["cases"]}
    if set(by_case) != set(keys):
        raise ValueError("The judge omitted a question")
    evaluated = {}
    for case in cases:
        qid = case["case"]
        candidates = {row["token"]: row for row in by_case[qid]}
        if set(candidates) != {row["token"] for row in case["candidates"]}:
            raise ValueError(f"Unexpected candidate labels for {qid}")
        evaluated[qid] = {}
        for lane, candidate in keys[qid].items():
            result = candidates[candidate["token"]]
            for grade, turn, criteria in zip(result["turns"], candidate["turns"], case["rubric"]["turns"], strict=True):
                states = grade["required"]
                if len(states) != len(criteria["required"]) or set(states) - {"correct", "missing", "wrong", "unclear"}:
                    raise ValueError(f"Unexpected rubric fields for {qid}")
                if type(grade["critical"]) is not bool or grade["citations"] not in CITATION_STATES:
                    raise ValueError(f"Unexpected verdict for {qid}")
                grade["score"] = rubric.score_turn(grade)
                if not turn["cited_pages"] and grade["citations"] in ("all", "some"):
                    grade["citations"] = "none"
            evaluated[qid][lane] = result
    return evaluated, dict(usage=usage, response=str((folder / "answer.txt").relative_to(OUT)))


def ready(questions):
    return [q for q in questions if all((OUT / "answers" / f"{q['id']}.{i}.json").is_file()
                                          for i in range(1, len(q["turns"]) + 1))]


def record_votes(questions, review, protocol):
    cases, keys, images = make_cases(questions, review)
    base = "-".join(q["id"] for q in questions)
    with ThreadPoolExecutor(max_workers=2) as pool:
        votes = [pool.submit(judge, cases, keys, images, protocol, f"{base}-judge{i+1}", bool(i))
                 for i in range(2)]
        opinions, calls = zip(*(task.result() for task in votes), strict=True)
    disputed = {q["id"] for q in questions if needs_third([scores[q["id"]] for scores in opinions])}
    third, third_call = {}, None
    if disputed:
        third_cases = [item for item in cases if item["case"] in disputed]
        ids = {p["image_id"] for case in third_cases for c in case["candidates"] for t in c["turns"]
               for p in t["cited_pages"] if "image_id" in p}
        third, third_call = judge(third_cases, {key: keys[key] for key in disputed},
                                  {k: images[k] for k in ids}, protocol, f"{base}-judge3")
    for q in questions:
        qid = q["id"]
        path = OUT / "grades" / f"{qid}.json"
        opinion = [scores[qid] for scores in opinions]
        if qid in third:
            opinion.append(third[qid])
            call_refs = [*calls, third_call]
        else:
            call_refs = calls
        source_counts = {lane: [len({(p["doc_id"], p["page"]) for p in t["cited_pages"]})
                                for t in keys[qid][lane]["turns"]] for lane in LANES}
        checked_files = [OUT / "answers" / f"{qid}.{i}.json" for i in range(1, len(q["turns"]) + 1)]
        save(path, dict(opinions=opinion, calls=call_refs, source_counts=source_counts,
                        direct_sha256=[sha(f) for f in checked_files]))
        print("graded", qid, {lane: consensus(opinion, lane) for lane in LANES}, flush=True)


def needs_third(opinions):
    one, two = opinions
    for lane in LANES:
        for first, second in zip(one[lane]["turns"], two[lane]["turns"], strict=True):
            if first["score"] != second["score"] or first["score"] is None:
                return True
            if first["citations"] != second["citations"]:
                return True
    return False


def majority(values, unresolved):
    counts = Counter(values)
    value, count = counts.most_common(1)[0]
    return value if count * 2 > counts.total() else unresolved


def consensus(opinions, lane):
    turns = [p[lane]["turns"] for p in opinions]
    return [dict(score=majority((t["score"] for t in votes), None),
                 citations=majority((t["citations"] for t in votes), "unknown"))
            for votes in zip(*turns, strict=True)]


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--follow", action="store_true")
    args = cli.parse_args()
    questions, _, protocol = inputs()
    if read(OUT / "run_lock.json") != protocol:
        raise ValueError("Answer protocol and locked input differ")
    review = rubric.Review()
    pending = [q for q in questions if not (OUT / "grades" / f"{q['id']}.json").is_file()]
    with rubric.grading_lock(OUT):
        while pending:
            available = ready(pending)
            active = args.follow and rubric.answer_process_running(OUT)
            if len(available) >= 3 or (available and not active) or available == pending:
                batch = available[:3]
                for attempt in range(2):
                    try:
                        record_votes(batch, review, protocol)
                        break
                    except (RuntimeError, ValueError, OSError) as error:
                        print("grading attempt failed", repr(error)[:500], flush=True)
                        if attempt:
                            raise
                pending = [q for q in pending if not (OUT / "grades" / f"{q['id']}.json").is_file()]
            elif active:
                time.sleep(10)
            else:
                break
    print("graded", len(questions) - len(pending), "/", len(questions), flush=True)


if __name__ == "__main__":
    main()
