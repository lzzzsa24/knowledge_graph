"""Re-evaluate only the self-built answers previously rejected for missing citations."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
from pathlib import Path
import time

import grade_standard_benchmark as grader
import publish_standard_benchmark as publisher
from run_standard_benchmark import OUT, PILOT, ROOT, OLD_SUITE, RUN_ID, STEMS, RUBRICS, load_inputs, paired, read, sha


REVISION = OUT.with_name(OUT.name + "_uncited")
NEW_ID = RUN_ID + "-uncited"
ERROR = "QAError: 模型回答缺少论文引用，已阻止展示，请重试。"


def baseline():
    questions, rubrics = load_inputs()
    lock = read(OUT / "run_lock.json")
    targets = []
    for question in questions:
        ident = question["id"]
        answer, _ = grader.collected_answer(ident, "demo")
        if answer["status"] == "error" and answer["error"] == ERROR:
            targets.append(ident)
        elif answer["status"] != "answered":
            raise ValueError(f"意外的原始答卷状态：{ident}")
    if Counter(x[0] for x in targets) != {"B": 58, "C": 3} or "B3" not in targets:
        raise ValueError("原始被拦题目与本轮范围不一致")
    return questions, rubrics, lock, targets


def collect():
    questions, _, lock, targets = baseline()
    scope, current = paired.inputs(read(OLD_SUITE / "bank.json"))
    if any(current[k] != lock[k] for k in ("channel", "model", "effort", "manifest_sha256", "generation")):
        raise ValueError("作答模型或检索范围与原批次不同")
    current["files"].update({p.relative_to(ROOT).as_posix(): sha(p) for p in (STEMS, RUBRICS)})
    changed = {k for k, v in current["files"].items() if lock["files"].get(k) != v}
    if changed - {str(Path("src/kg_pilot/qa.py")), str(Path("web/native.py"))}:
        raise ValueError(f"题库、索引或其他检索代码与原批次不同：{changed}")
    paired.write_once(REVISION / "run_lock.json", {**lock, "files": current["files"], "retest_of": RUN_ID,
                      "retested_questions": targets, "reused_answer": "B3", "updated_files": sorted(changed)})
    paired.configure_runtime(REVISION)
    items = [{"id": q["id"], "group": q["类别"], "turns": [q["题面"]]} for q in questions
             if q["id"] in targets and q["id"] != "B3"]
    def answer(item):
        for attempt in range(3):
            try:
                paired.product_run.run_item("demo", item, scope, current)
                return
            except (paired.product_run.qa.QAError, RuntimeError) as exc:
                if attempt == 2 or "usage limit" in str(exc).lower():
                    raise
                print(f"{item['id']} 重试：{exc}", flush=True)
                time.sleep(12)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(answer, items))


def grade():
    questions, rubrics, lock, targets = baseline()
    scope = read(ROOT / lock["source_scope_file"])
    numeric = read(grader.NUMERIC)["题目"]
    selected = [q for q in questions if q["id"] in targets]
    with ThreadPoolExecutor(max_workers=2) as pool:
        for index, block in enumerate(batched(selected, 4), 1):
            rows = []
            for q in block:
                answer = grader.collected_answer(q["id"], "demo", REVISION)
                if answer is None:
                    continue
                if answer[0]["status"] != "answered":
                    raise ValueError(f"补测未返回正文：{q['id']}")
                rows.append({"demo": answer})
            if len(rows) != len(block):
                continue
            entries, keys = grader.packet(block, rubrics, rows, scope, {}, numeric)
            if len(keys) != len(block):
                raise ValueError("本批的盲评答卷不全")
            jobs = [pool.submit(grader.score, f"batch-{index:02}", j, entries, keys, REVISION)
                    for j in grader.JUDGES]
            for job in jobs:
                job.result()


def publish():
    _, _, _, targets = baseline()
    archive, summary = publisher.build(revision=REVISION, revision_id=NEW_ID)
    previous = read(publisher.STATIC / f"{RUN_ID}-scores.json")
    old = publisher.Archive.model_validate_json((PILOT / f"evaluation/published/{RUN_ID}.json").read_bytes())
    if summary["missing"] or summary["paired"]["total"] != 256 or previous["routes"]["native"] != summary["routes"]["native"]:
        raise ValueError("评阅未齐或对照系统分数发生变动")
    for current, first in zip(archive.questions, old.questions, strict=True):
        if current.id != first.id or current.prompt != first.prompt or current.answers["native"] != first.answers["native"]:
            raise ValueError(f"原题或对照答卷发生变化：{first.id}")
        if current.id not in targets and current.answers["demo"] != first.answers["demo"]:
            raise ValueError(f"补测范围外的自建答卷发生变化：{first.id}")
    for judge, model in grader.JUDGES.items():
        original_criteria = {}
        for path in (OUT / "grades").glob(f"*/{judge}/input.json"):
            packet = read(path)
            if packet["prompt"] != grader.PROMPT or (packet["model"], packet["effort"]) != (model, grader.EFFORT):
                raise ValueError("原评审模型或指令与复评不同")
            for entry in packet["entries"]:
                original_criteria[entry["question"]] = {k: v for k, v in entry.items() if k != "answers"}
        for path in (REVISION / "grades").glob(f"*/{judge}/input.json"):
            packet = read(path)
            for entry in packet["entries"]:
                if {k: v for k, v in entry.items() if k != "answers"} != original_criteria[entry["question"]]:
                    raise ValueError("复评所用参考答案、分项判据或数值复算与原评不同")
    before = previous["routes"]
    after = summary["routes"]
    summary["retest_comparison"] = {
        "previous_run": RUN_ID, "questions": len(targets), "full_points": after["demo"]["max_score"],
        "previous_native_lead": before["native"]["score"] - before["demo"]["score"],
        "native_lead": after["native"]["score"] - after["demo"]["score"],
    }
    publisher.publish_results(archive, summary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage", choices=("answers", "grade", "publish"))
    args = cli.parse_args()
    REVISION.mkdir(exist_ok=True)
    if args.stage == "answers":
        with paired.process_lock(REVISION):
            collect()
    else:
        directory = REVISION / "grades"
        directory.mkdir(exist_ok=True)
        with paired.process_lock(directory):
            if args.stage == "grade":
                grade()
            else:
                publish()
