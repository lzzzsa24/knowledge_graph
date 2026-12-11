"""Replay old D answers with faithful evidence, then test both product routes on D1–D64."""
import argparse
import errno
import msvcrt
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import batched
from pathlib import Path
import time

import grade_standard_benchmark as grading
from run_standard_benchmark import OUT, PILOT, ROOT, OLD_SUITE, STEMS, RUBRICS, load_inputs, paired, read, sha

REV = OUT.with_name("hb_standard_d64_evidence_20261206")
OLD = REV / "old_regraded"
NEW = REV / "new"


def inputs():
    questions, rubrics = load_inputs()
    lock = read(OUT / "run_lock.json")
    for path in (STEMS, RUBRICS, PILOT / "framework/native_library/manifest.json", ROOT / lock["source_scope_file"]):
        if sha(path) != (lock["files"].get(str(path.relative_to(ROOT))) or lock["files"][path.relative_to(ROOT).as_posix()]):
            raise ValueError(f"冻结文件已变动：{path}")
    return [q for q in questions if q["id"].startswith("D")], rubrics, lock


def original_packets():
    records = {}
    for path in (OUT / "grades").glob("*/J1/input.json"):
        batch = read(path)
        other = read(path.parent.parent / "J2/input.json")
        if batch["entries"] != other["entries"] or batch["keys"] != other["keys"]:
            raise ValueError("原双评材料不一致")
        for entry in batch["entries"]:
            for answer in entry["answers"]:
                key = batch["keys"][answer["id"]]
                records[key["question"], key["lane"]] = (entry, answer, key)
    return records


def grade(old):
    questions, rubrics, lock = inputs()
    original = original_packets()
    scope = read(ROOT / lock["source_scope_file"])
    catalog = {p["doc_id"]:p for p in read(PILOT / "catalog/papers.json")}
    source, dest = (OUT, OLD) if old else (NEW, NEW)
    jobs, changed = [], []
    for number, block in enumerate(batched(questions, 2), 1):
        rows = [{lane:grading.collected_answer(q["id"],lane,source) for lane in paired.LANES} for q in block]
        if not all(all(row.values()) for row in rows):
            if old:
                raise ValueError("缺失历史答卷")
            continue
        entries, keys = grading.packet(block,rubrics,rows,scope,catalog,{})
        if len(keys) != 2*len(block):
            raise ValueError(f"答卷缺失：{[q['id'] for q in block]}")
        selected = []
        for entry in entries:
            keep = []
            for a in entry["answers"]:
                k = keys[a["id"]]
                prev, prior_answer, prior_key = original[k["question"],k["lane"]]
                if {i:v for i,v in prev.items() if i!="answers"} != {i:v for i,v in entry.items() if i!="answers"}:
                    raise ValueError("题面或评阅依据变化")
                if old and (prior_key != k or prior_answer["text"] != a["text"]):
                    raise ValueError("原答卷版本变化")
                if old and prior_answer == a:
                    del keys[a["id"]]
                else:
                    keep.append(a)
                    changed.append([k["question"],k["lane"]])
            if keep:
                selected.append({**entry,"answers":keep})
        if selected:
            for j in grading.JUDGES:
                jobs.append((f"batch-{number:02}",j,selected,keys,dest,source/"answers/media"))
    if old:
        paired.write_once(dest/"affected.json",changed)
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(grading.score,*job) for job in jobs]
        for future in as_completed(futures):
            future.result()


def collect():
    questions, _, old = inputs()
    scope, frozen = paired.inputs(read(OLD_SUITE / "bank.json"))
    if any(frozen[k] != old[k] for k in ("generation","manifest_sha256","corpus_documents","model","effort")):
        raise ValueError("检索范围或模型设置变化")
    for path in (STEMS, RUBRICS, ROOT/"web/study_evidence.py", ROOT/"web/citation_search.py", Path(grading.__file__).resolve()):
        frozen["files"][str(path.relative_to(ROOT))]=sha(path)
    paired.write_once(NEW/"run_lock.json",frozen)
    paired.configure_runtime(NEW)
    jobs = [(q,lane) for q in questions for lane in paired.LANES]
    def run(job):
        q,lane=job
        item={"id":q["id"],"group":q["类别"],"turns":[q["题面"]]}
        for attempt in range(3):
            try:
                paired.product_run.run_item(lane,item,scope,frozen)
                return
            except (RuntimeError,paired.product_run.qa.QAError) as error:
                if attempt==2 or "usage limit" in str(error).lower():
                    raise
                print(f"{lane} {q['id']} retry: {error}",flush=True)
                time.sleep(12)
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures=[pool.submit(run,j) for j in jobs]
        for future in as_completed(futures):
            future.result()


def collecting():
    with (NEW/"process.lock").open("ab+") as fp:
        fp.seek(0)
        try:
            msvcrt.locking(fp.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as error:
            if error.errno == errno.EACCES:
                return True
            raise
        fp.seek(0)
        msvcrt.locking(fp.fileno(),msvcrt.LK_UNLCK,1)
        return False


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage",choices=("old","answers","new"))
    cli.add_argument("--follow",action="store_true",help="Grade ready pairs until the answer runner exits")
    args=cli.parse_args()
    stage=args.stage
    target=OLD if stage=="old" else NEW
    target.mkdir(parents=True,exist_ok=True)
    lock=target if stage=="answers" else target/"grades"
    lock.mkdir(exist_ok=True)
    with paired.process_lock(lock):
        if stage=="answers":
            collect()
        elif stage=="new" and args.follow:
            while collecting():
                grade(False)
                time.sleep(30)
            grade(False)
        else:
            grade(stage=="old")
