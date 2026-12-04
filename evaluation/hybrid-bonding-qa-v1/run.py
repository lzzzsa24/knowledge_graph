"""Run a versioned paired test using the existing product QA entry points."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import builtins
import msvcrt
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PILOT = ROOT / "pilot"
sys.path.insert(0, str(PILOT / "evaluation/private/hb_216_20261201"))
import run as product_run
from prepare import read, sha, write_once
from kg_pilot import codex_subscription
from verify import check


PILOT_IDS = """
HB26-H005 PRO-018 HB26-H003 HBX-21 HB26-H065 PRO-049 FULL-02 HB26-X005
PRO-001 PRO-007 PRO-010 PRO-016 PRO-020 PRO-025 PRO-034 PRO-041 PRO-050 PRO-055
HBX-01 HBX-17 HBX-22 HBX-23 HBX-24 HB26-F011
HB26-H080 HB26-D020 HB26-H040 HB26-D028 HB26-H001 HB26-H076
""".split()
LANES = ("demo", "native")


def inputs(bank):
    manifest = read(product_run.MANIFEST)
    scope_path = ROOT / bank["scope_path"]
    scope = read(scope_path)
    indexed = manifest["documents"]
    if set(indexed) != set(scope):
        raise RuntimeError("RAG-Anything index must contain the frozen set of 216 PDFs")
    catalog = {r["doc_id"]: r for r in read(PILOT / "catalog/papers.json")}
    for doc, record in scope.items():
        if any(record[k] != indexed[doc][k] for k in ("sha256", "pages")):
            raise RuntimeError(f"RAG-Anything index revision differs for {doc}")
        if sha(ROOT / catalog[doc]["local_path"]) != record["sha256"]:
            raise RuntimeError(f"PDF revision differs for {doc}")
    db_path = PILOT / "indexes/pilot.sqlite"
    with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as db:
        if {r[0] for r in db.execute("SELECT DISTINCT doc_id FROM evidence")} != set(scope):
            raise RuntimeError("Self-built index must contain the frozen set of 216 PDFs")
    status = product_run.qa.generation_settings("subscription", product_run.MODEL)[0]
    if status["model"] != product_run.MODEL or status["effort"] != "high":
        raise RuntimeError("Expected GPT-6.2 Sol High for both routes")
    stamped = [HERE / "bank.json", HERE / bank["review_file"], scope_path, product_run.MANIFEST,
               db_path, Path(product_run.__file__), Path(__file__)]
    stamped.extend(ROOT / name for name in (
        "web/native.py", "src/kg_pilot/qa.py", "src/kg_pilot/native_query.py",
        "src/kg_pilot/native_query_index.py", "src/kg_pilot/retrieval.py", "src/kg_pilot/page_quotes.py",
        "src/kg_pilot/cross_paper.py", "src/kg_pilot/codex_subscription.py", "src/kg_pilot/subscription.py",
        "pilot/indexes/qdrant/collection/pilot_evidence_bge_m3/storage.sqlite",
    ))
    return scope, {
        "edition": bank["edition"], "model": status["model"], "effort": status["effort"],
        "channel": "subscription", "transport": "websocket-disabled", "generation": manifest["generation"],
        "manifest_sha256": sha(product_run.MANIFEST), "corpus_documents": len(scope),
        "files": {str(p.relative_to(ROOT)): sha(p) for p in stamped}, "pilot_ids": PILOT_IDS,
    }


@contextmanager
def process_lock(output):
    with (output / "process.lock").open("ab+") as handle:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def configure_runtime(output):
    temporary = output / "temp"
    temporary.mkdir(exist_ok=True)
    os.environ.update(TMP=str(temporary), TEMP=str(temporary), TOKENIZERS_PARALLELISM="false")
    tempfile.tempdir = str(temporary)
    mkdir = os.mkdir

    def local_mkdir(path, mode=0o777, *, dir_fd=None):
        if mode == 0o700 and Path(path).is_relative_to(temporary):
            mode = 0o777  # Inherit the local workspace ACL on Windows.
        return mkdir(path, mode, dir_fd=dir_fd)

    os.mkdir = local_mkdir
    subscribe = codex_subscription.run_subscription

    def complete(*args, **kwargs):
        kwargs.setdefault("supports_websockets", False)
        try:
            return subscribe(*args, **kwargs)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Generation diagnostic: {type(exc).__name__}: {str(exc)[:480]}", flush=True)
            raise

    codex_subscription.run_subscription = complete
    product_run.OUT = output / "answers"
    product_run.install_trace()


def run_lane(lane, items, scope, frozen, workers):
    def answer(item):
        for attempt in range(2):
            try:
                return product_run.run_item(lane, item, scope, frozen)
            except product_run.qa.QAError as error:
                if "CLI" not in str(error) or attempt:
                    raise
                print(f"Retrying {lane} {item['id']} after generation error", flush=True)
                time.sleep(20)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(items), workers):
            for task in [pool.submit(answer, item) for item in items[start:start + workers]]:
                task.result()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--stage", choices=("pilot", "natural", "full"), default="pilot")
    cli.add_argument("--limit", type=int)
    cli.add_argument("--workers", type=int, choices=(1, 2), default=1, help="Concurrent questions per route")
    cli.add_argument("--check", action="store_true")
    args = cli.parse_args()

    bank = read(HERE / "bank.json")
    check()
    scope, frozen = inputs(bank)
    by_id = {q["id"]: q for q in bank["questions"]}
    pilot = [by_id[qid] for qid in PILOT_IDS]
    want = {"专业开放问答": 12, "基础原理与工程问题": 8, "给定论文的技术问答": 10}
    if len(set(PILOT_IDS)) != 30 or Counter(q["section"] for q in pilot) != want:
        raise RuntimeError("Pilot does not match the planned strata")
    if not {q["id"] for q in by_id.values() if q.get("prompt_revisions")} <= set(PILOT_IDS):
        raise RuntimeError("Pilot is missing revised prompts")
    if args.stage == "pilot":
        selected = pilot
    elif args.stage == "natural":
        selected = [q for q in by_id.values() if not q["paper_titles_provided"]]
    else:
        selected = list(by_id.values())
    selected = selected[:args.limit]
    items = [{"id": q["id"], "group": q["section"], "turns": q["turns"]} for q in selected]
    output = PILOT / "evaluation/private" / f"hybrid_bonding_qa_{bank['edition']}_paired"
    output.mkdir(exist_ok=True)
    with process_lock(output):
        write_once(output / "run_lock.json", frozen)
        print(f"{bank['edition']} | {len(scope)} PDFs | index generation {frozen['generation']} | "
              f"{len(items)} questions, {sum(len(q['turns']) for q in items)} turns per route", flush=True)
        if not args.check:
            configure_runtime(output)
            with ThreadPoolExecutor(max_workers=len(LANES)) as pool:
                for task in [pool.submit(run_lane, lane, items, scope, frozen, args.workers) for lane in LANES]:
                    task.result()


if __name__ == "__main__":
    main()
