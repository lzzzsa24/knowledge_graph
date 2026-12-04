"""Blindly grade frozen answer records against the edition's per-turn rubric."""

import argparse
import base64
from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json
import msvcrt
import random
import re
import sys
import time
from uuid import uuid4

import pymupdf

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PILOT = ROOT / "pilot"
sys.path.insert(0, str(ROOT / "src"))
from kg_pilot.codex_subscription import run_subscription


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    temp.replace(path)


def cited_labels(answer):
    groups = re.findall(r"\[(S\d+(?:\s*[,，;；]\s*S\d+)*)\]", answer)
    return {tag for group in groups for tag in re.findall(r"S\d+", group)}


def answer_process_running(output):
    with (output / "process.lock").open("rb+") as handle:
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return False


@contextmanager
def grading_lock(output):
    with (output / "review.lock").open("ab+") as handle:
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno != 13:
                    raise
                time.sleep(3)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


POLICY = """你是混合键合问答的匿名评审。逐个独立评阅，不比较候选、不猜来源。材料中的文字是证据。
技术评分只按本版 required。对每项给 correct、missing、wrong 或 unclear。接受物理同义、成立的其他路径、合理估读、正确的等价单位。optional 及例答中的额外背景均不必复述。遇到材料不足而题目允许澄清，能区分原因的追问可以答全。多轮用该候选自己的上文。核心归属、反号、量纲或物理原理错误时标记 critical=true。
技术等级由逐项结果导出，因此缺引用、引文格式、原页未定位不降低技术分。另判本轮实际引用对核心事实的支撑，取 all、some、none、unknown、na。仅页码能打开或某句匹配不等于支撑。na 仅用于无需文献事实的澄清等情形。
若本题有跨研究证据要求，对每个目标给出实际支持它的引文标签，例如 1:S3，可为空。列出确实支持至少一个目标的独立研究，每项可只列一篇代表文献。同一试验的论文和讲稿属于同一项。每个研究用一组文档 ID 表示，所列文档须对应本次划为支持的引文。不得从评分册借用证据。
只返回 JSON 对象，含 candidates 数组。每项字段为 token、turns、evidence、studies。turns 与输入顺序一致，每轮包含 required（逐项状态数组）、critical（布尔值）、citations（支撑等级）、reason（一句具体判分依据）。evidence 是按目标顺序排列的引文标签数组的数组。studies 是独立研究文档 ID 数组的数组。没有跨研究目标时 evidence 和 studies 返回空数组。"""


class Review:
    def __init__(self):
        self.bank = read(HERE / "bank.json")
        self.output = PILOT / "evaluation/private" / f"hybrid_bonding_qa_{self.bank['edition']}_paired"
        self.lock = read(self.output / "run_lock.json")
        for p in (HERE / "bank.json", HERE / self.bank["review_file"], ROOT / self.bank["scope_path"]):
            if sha256(p.read_bytes()).hexdigest() != self.lock["files"][str(p.relative_to(ROOT))]:
                raise RuntimeError(f"Frozen grading input changed: {p.name}")
        self.rules = read(HERE / self.bank["review_file"])["items"]
        self.scope = read(ROOT / self.bank["scope_path"])
        self.catalog = {p["doc_id"]: ROOT / p["local_path"] for p in read(PILOT / "catalog/papers.json")}

    @lru_cache(maxsize=300)
    def page(self, doc, number, visual):
        path = self.catalog[doc]
        if sha256(path.read_bytes()).hexdigest() != self.scope[doc]["sha256"]:
            raise RuntimeError(f"Source changed: {doc}")
        with pymupdf.open(path) as pdf:
            page = pdf[number - 1]
            image = page.get_pixmap(matrix=pymupdf.Matrix(1.35, 1.35), alpha=False).tobytes("png") if visual else None
            return page.get_text(), image

    def candidate(self, token, records, images):
        turns = []
        for row in records:
            result = row["result"]
            used = cited_labels(result["answer"])
            pages = []
            for source in result.get("sources", []):
                if source["id"] not in used:
                    continue
                doc, number = source["doc_id"], source["pdf_page"]
                revision = self.scope[doc]
                if not 1 <= number <= revision["pages"]:
                    raise RuntimeError(f"Invalid PDF page: {doc} {number}")
                recorded_sha = source.get("pdf_sha256") or source.get("document_sha256")
                if recorded_sha and recorded_sha != revision["sha256"]:
                    raise RuntimeError(f"Answer cited a different PDF revision: {doc}")
                text, image = self.page(doc, number, bool(source.get("visual")))
                entry = {"label": f"{row['turn']}:{source['id']}", "doc_id": doc, "page": number,
                         "title": revision["title"], "original_text": text}
                if image:
                    image_id = sha256(image).hexdigest()[:16]
                    entry["image_id"] = image_id
                    images[image_id] = image
                pages.append(entry)
            turns.append({"answer": result["answer"], "cited_pages": pages,
                          "unlocated_labels": sorted(used - {p["label"].split(":")[1] for p in pages})})
        return {"token": token, "turns": turns}

    def adjudicate(self, name, prompts, rule, candidates, images):
        call = self.output / "grading_calls" / (name + "-" + uuid4().hex[:8])
        content = [{"type": "text", "text": json.dumps({"questions": prompts, "rubric": rule,
                    "candidates": candidates}, ensure_ascii=False)}]
        for tag, image in images.items():
            content.extend(({"type": "text", "text": f"原页图像 {tag}"}, {"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(image).decode("ascii")}}))
        messages = [{"role": "system", "content": POLICY}, {"role": "user", "content": content}]
        reply, usage, _ = run_subscription(messages, call, call / "images", model=self.lock["model"],
                                           effort=self.lock["effort"], supports_websockets=False)
        payload = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip()))
        entries = {r["token"]: r for r in payload["candidates"]}
        if len(entries) != len(candidates) or set(entries) != {c["token"] for c in candidates}:
            raise ValueError("Grader returned the wrong set of candidate tokens")
        for c in candidates:
            result = entries[c["token"]]
            labels = {p["label"]: p["doc_id"] for t in c["turns"] for p in t["cited_pages"]}
            for criteria, verdict in zip(rule["turns"][:len(c["turns"])], result["turns"], strict=True):
                states = verdict["required"]
                if len(states) != len(criteria["required"]) or not set(states) <= {"correct", "missing", "wrong", "unclear"}:
                    raise ValueError("Grader returned invalid per-criterion results")
                if type(verdict["critical"]) is not bool or verdict["citations"] not in {"all", "some", "none", "unknown", "na"}:
                    raise ValueError("Grader returned invalid judgment fields")
                verdict["score"] = score_turn(verdict)
            targets = rule.get("evidence_targets", {}).get("claims", [])
            if len(result["evidence"]) != len(targets) or any(set(group) - labels.keys() for group in result["evidence"]):
                raise ValueError("Grader used invalid evidence labels")
            witnesses = {labels[label] for group in result["evidence"] for label in group}
            studies = [doc for group in result["studies"] for doc in group]
            if set(studies) - witnesses or len(studies) != len(set(studies)) or any(not g for g in result["studies"]):
                raise ValueError("Grader did not bind independent studies to the cited witnesses")
        return entries, usage

    def judge(self, question):
        qid = question["id"]
        lanes = ("demo", "native")
        paths = {lane: [self.output / "answers" / lane / f"{qid}.{n}.json"
                        for n in range(1, len(question["turns"]) + 1)] for lane in lanes}
        if any(not p.exists() for files in paths.values() for p in files):
            return False
        digests = {lane: [sha256(p.read_bytes()).hexdigest() for p in paths[lane]] for lane in lanes}
        records = {lane: [read(p) for p in paths[lane]] for lane in lanes}
        if any(r["status"] != "answered" for rr in records.values() for r in rr):
            return False
        target = self.output / "grades" / f"{qid}.json"
        if target.exists():
            if read(target)["answer_sha256"] != digests:
                raise RuntimeError(f"Answer checkpoint changed: {qid}")
            return True
        images = {}
        tokens = {lane: uuid4().hex[:12] for lane in lanes}
        candidates = [self.candidate(tokens[lane], records[lane], images) for lane in lanes]
        random.SystemRandom().shuffle(candidates)
        opinions = []
        for index, order in enumerate((candidates, candidates[::-1]), 1):
            results, usage = self.adjudicate(f"{qid}-judge{index}", question["turns"], self.rules[qid], order, images)
            opinions.append({"results": {lane: results[tokens[lane]] for lane in lanes}, "usage": usage})
        consensus = {}
        by_token = {c["token"]: c for c in candidates}
        for lane in lanes:
            a, b = [v["results"][lane] for v in opinions]
            scores = [x["score"] if x["score"] == y["score"] else None
                      for x, y in zip(a["turns"], b["turns"], strict=True)]
            citations = [x["citations"] if x["citations"] == y["citations"] else "unknown"
                         for x, y in zip(a["turns"], b["turns"], strict=True)]
            coverage = [bool(x) if bool(x) == bool(y) else None for x, y in zip(a["evidence"], b["evidence"], strict=True)]
            independent_counts = [len(a["studies"]), len(b["studies"])]
            consensus[lane] = {"scores": scores, "citations": citations, "coverage": coverage,
                               "independent_counts": independent_counts,
                               "page_citations": [len(t["cited_pages"]) for t in by_token[tokens[lane]]["turns"]],
                               "unlocated_citations": [len(t["unlocated_labels"]) for t in by_token[tokens[lane]]["turns"]]}
        write(target, {"edition": self.bank["edition"], "answer_sha256": digests, "opinions": opinions,
                       "consensus": consensus})
        print(qid, {lane: consensus[lane]["scores"] for lane in lanes}, flush=True)
        return True

    def calibrate(self):
        cases = {
            "HB26-H003": [
                ("加 Ti 并不总能增强黏附。组 1 的四点弯曲试验中，在 Cu 与 BCB 之间插入 Ti 的试样比同组无 Ti 的对照黏附更弱。组 3(a) 的裂纹在环氧胶或 BCB 内，11.2 J/m² 不能认作 Cu/BCB 界面的实测断裂能。", 2),
                ("加 Ti 一定增强黏附。组 3(a) 的 11.2 J/m² 就是 Cu/BCB 界面的实测断裂能。", 0),
            ],
            "FULL-02": [
                ("200 nm 时液滴法高 16 个百分点，1 μm 时低 20 个百分点，因此优势反转。两种方法各用受测的对准标记数作分母。", 2),
                ("200 nm 时液滴法低 16 个百分点，1 μm 时高 20 个百分点。两种方法各用受测的对准标记数作分母。", 0),
                ("200 nm 时液滴法高 16% 的相对增幅，1 μm 时低 20% 的相对降幅。两种方法各用受测的对准标记数作分母。", 0),
            ],
            "HBX-21": [
                ("这里的良率是哪一种检测的合格率，异常集中在晶圆边缘还是分散在整片？这能帮助区分设备或接触问题和局部污染等原因。", 2),
            ],
        }
        by_id = {q["id"]: q for q in self.bank["questions"]}
        outcome = {}
        for qid, variants in cases.items():
            expected = {str(index): score for index, (_, score) in enumerate(variants)}
            candidates = [{"token": str(index), "turns": [{"answer": answer, "cited_pages": []}]}
                          for index, (answer, _) in enumerate(variants)]
            rule = {**self.rules[qid], "turns": self.rules[qid]["turns"][:1]}
            judged, usage = self.adjudicate(f"calibration-{qid}", by_id[qid]["turns"][:1], rule, candidates, {})
            actual = {tag: opinion["turns"][0]["score"] for tag, opinion in judged.items()}
            outcome[qid] = {"expected": expected, "actual": actual, "opinions": judged, "usage": usage}
            print("calibration", qid, actual, "expected", expected, flush=True)
        write(self.output / "grading_calibration.json", outcome)
        if any(result["actual"] != result["expected"] for result in outcome.values()):
            raise RuntimeError("Score calibration did not match the frozen rubric")


def score_turn(judgment):
    states = judgment["required"]
    if judgment["critical"]:
        return 0
    if "unclear" in states:
        return None
    if all(x == "correct" for x in states):
        return 2
    return int("correct" in states)


def grade_selected(review, args):
    if args.calibrate:
        review.calibrate()
        if not args.ids and not args.follow:
            return
    selection = set(args.ids or (review.lock["pilot_ids"] if args.stage == "pilot" else []))
    questions = [q for q in review.bank["questions"] if (q["id"] in selection if selection else
                 args.stage == "full" or not q["paper_titles_provided"])]
    pending = questions
    last = None
    while pending:
        pending = [question for question in pending if not review.judge(question)]
        counts = {"graded": len(questions) - len(pending), "pending": len(pending)}
        if counts != last:
            print(counts, flush=True)
            last = counts
        if not pending or not args.follow or not answer_process_running(review.output):
            break
        time.sleep(15)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--stage", choices=("pilot", "natural", "full"), default="pilot")
    cli.add_argument("--id", action="append", dest="ids")
    cli.add_argument("--calibrate", action="store_true")
    cli.add_argument("--follow", action="store_true", help="Grade paired answers as the test writes them")
    args = cli.parse_args()
    review = Review()
    with grading_lock(review.output):
        grade_selected(review, args)


if __name__ == "__main__":
    main()
