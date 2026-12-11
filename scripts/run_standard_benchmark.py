"""Run the versioned hybrid-bonding benchmark on the two product QA routes."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import random
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
BENCHMARK = ROOT / "outputs/hybrid-bonding-benchmark-256"
STEMS = BENCHMARK / "256道题题面.json"
RUBRICS = BENCHMARK / "256道题与评分.json"
OLD_SUITE = ROOT / "evaluation/hybrid-bonding-qa-v1"
sys.path.insert(0, str(OLD_SUITE))
spec = spec_from_file_location("paired_product_eval", OLD_SUITE / "run.py")
paired = module_from_spec(spec)
spec.loader.exec_module(paired)

PILOT = paired.PILOT
OUT = PILOT / "evaluation/private/hb_standard_256_v096_20261205"
LANES = paired.LANES
RUN_ID = "hb-standard256-v096-20261205"
read, sha = paired.read, paired.sha


def load_inputs():
    pure, grading = read(STEMS), read(RUBRICS)
    assert pure["版本"] == grading["版本"] == "pilot-256-v0.96"
    questions = pure["题目"]
    assert questions == [{key: q[key] for key in row} for row, q in zip(questions, grading["题目"], strict=True)]
    assert {q["id"] for q in questions} == {f"{category}{i}" for category in "ABCD" for i in range(1, 65)}
    assert sorted(Counter(q["类别"] for q in questions).values()) == [64] * 4
    return questions, {q["id"]: q for q in grading["题目"]}


def freeze():
    questions, _ = load_inputs()
    old_bank = read(OLD_SUITE / "bank.json")
    scope, product = paired.inputs(old_bank)
    product.pop("pilot_ids")
    product["edition"] = "pilot-256-v0.96"
    for filename in (STEMS, RUBRICS):
        product["files"][filename.relative_to(ROOT).as_posix()] = sha(filename)
    product["routes"] = {
        "demo": "自建 RAG",
        "native": "RAG-Anything mix（网页问答）",
    }
    product["retrieval_scope"] = "两路使用同一版项目文献检索；系统可检索项目文献，网页外检索关闭。"
    product["source_scope_file"] = old_bank["scope_path"]
    out = OUT / "run_lock.json"
    OUT.mkdir(exist_ok=True)
    paired.write_once(out, product)
    return questions, scope, product


def question_order(questions):
    ordered = [next(q for q in questions if q["id"] == f"{c}1") for c in "ABCD"]
    rest = [q for q in questions if q not in ordered]
    random.Random(20261205).shuffle(rest)
    return ordered + rest


def run_answers(args):
    questions, scope, protocol = freeze()
    if args.check:
        print(protocol["edition"], len(questions), protocol["model"], protocol["effort"], f"generation={protocol['generation']}",
              f"pdfs={len(scope)}", flush=True)
        return
    selected = question_order(questions)[:args.limit]
    items = [{"id": q["id"], "group": q["类别"], "turns": [q["题面"]]} for q in selected]
    with paired.process_lock(OUT):
        paired.configure_runtime(OUT)
        print(f"{RUN_ID} | {len(items)} 题 × 2 | {protocol['model']} {protocol['effort']}", flush=True)
        with ThreadPoolExecutor(max_workers=len(LANES)) as pool:
            futures = [pool.submit(paired.run_lane, lane, items, scope, protocol, args.workers) for lane in LANES]
            for future in futures:
                future.result()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--limit", type=int, choices=range(1, 257), metavar="1–256")
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    run_answers(parser.parse_args())
