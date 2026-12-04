"""Offline provenance, rubric and PDF anchor checks for the proposed 216-paper bank."""
from collections import Counter, defaultdict
from hashlib import file_digest, sha256
import json
import math
from pathlib import Path
import re
import unicodedata

import pymupdf


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PRIVATE = ROOT / "pilot/evaluation/private"


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def source_prompts():
    old = PRIVATE / "hb_tech_20261129"
    prompts = {}
    for q in read(old / "questions.json")["items"]:
        turns = [t["prompt"] for t in q["turns"]]
        if q["source_titles"]:
            header = "本题研究" if q["language"] == "zh" else "Studies for this question"
            turns[0] = "\n".join([header, *q["source_titles"]]) + "\n\n" + turns[0]
        prompts[q["id"]] = turns
    natural = old / "blind_cross_paper"
    keys = {q["id"]: q for q in read(natural / "grading_key.json")["items"]}
    for q in read(natural / "questions.json"):
        followup = keys[q["id"]].get("clarification")
        prompts[q["id"]] = [q["question"]] + ([followup["user_reply"]] if followup else [])
    for n, row in enumerate(read(PRIVATE / "hb_216_20261201/新增题设计.json"), 1):
        prompts[f"FULL-{n:02}"] = [row[1]]
    for q in read(ROOT / "web/static/evaluation/professional-v1.json"):
        prompts[q["id"]] = q["turns"]
    return prompts


def compact(s):
    # Reproduce the historical locator check; signs and punctuation are not validated by it.
    return re.sub(r"[^\w%]+", "", unicodedata.normalize("NFKC", s).casefold())


def check_calculation(case):
    values = case["inputs"]
    operations = {
        "percentage_point_difference": ("个百分点", lambda a, b: a - b),
        "difference": ("个", lambda a, b: a - b),
        "percent_drop": ("%", lambda original, final: 100 * (original - final) / original),
        "product_percent": ("%", lambda *terms: 100 * math.prod(terms)),
        "root_percent": ("%", lambda chain, n: 100 * chain ** (1 / n)),
        "ratio": ("倍", lambda numerator, denominator: numerator / denominator),
    }
    unit, calculate = operations[case["operation"]]
    assert unit == case["unit"] and math.isclose(
        calculate(*values), case["result"], rel_tol=0.0003, abs_tol=1e-9
    ), case


def check():
    bank = read(HERE / "bank.json")
    scope = read(ROOT / bank["scope_path"])
    assert len(scope) == 216 and sha(ROOT / bank["scope_path"]) == bank["scope_file_sha256"]
    originals = source_prompts()
    questions = {q["id"]: q for q in bank["questions"]}
    assert len(questions) == len(bank["questions"]) == 238 and originals.keys() == questions.keys()
    assert len({tuple(q["turns"]) for q in questions.values()}) == 238
    assert sum(map(len, originals.values())) == 265
    revised = set()
    for qid, archived in originals.items():
        q = questions[qid]
        assert len(q["turns"]) == len(archived), qid
        revisions = q.get("prompt_revisions", [])
        changes = {i for i, (a,b) in enumerate(zip(archived, q["turns"]), 1) if a != b}
        assert len(changes) == len(revisions) and changes == {r["turn"] for r in revisions}, qid
        for r in revisions:
            i = r["turn"] - 1
            assert sha256(archived[i].encode()).hexdigest() == r["from_sha256"], qid
            assert sha256(q["turns"][i].encode()).hexdigest() == r["to_sha256"], qid
            if q["paper_titles_provided"]:
                assert archived[i].split("\n\n", 1)[0] == q["turns"][i].split("\n\n", 1)[0]
            revised.add(qid)
    assert len(revised) == 8 and all(q["turns"][1:] == originals[q["id"]][1:] for q in questions.values())
    assert sum(p["pages"] for p in scope.values()) == bank["corpus_pages"] == 2805
    assert Counter(q["section"] for q in questions.values()) == {
        "专业开放问答": 56, "基础原理与工程问题": 50, "给定论文的技术问答": 132
    }
    for source in bank["source_files"].values():
        for name in ("questions", "grading_key"):
            assert sha(ROOT / source[name+"_path"]) == source[name+"_sha256"]
    gold = read(PRIVATE / "hb_216_20261201/grading_key.json")
    pro = read(ROOT / "evaluation/professional-v1/grading_key.json")["items"]
    assert set(gold) | set(pro) == set(questions) and not (set(gold) & set(pro))
    anchors = defaultdict(lambda: defaultdict(set))
    for qid, item in gold.items():
        for e in item.get("evidence", []):
            assert e["sha256"] == scope[e["doc_id"]]["sha256"]
            anchors[e["doc_id"]][e["pdf_page"], e["anchor"]].add(qid)
        for role in item.get("roles", []):
            for a in role.get("anchors", []):
                anchors[role["doc_id"]][a["pdf_page"], a["quote"]].add(qid)
    catalog = {p["doc_id"]: ROOT / p["local_path"] for p in read(ROOT / "pilot/catalog/papers.json")}
    located = set()
    visual_pages = set()
    covered = set()
    failures = []
    for doc, refs in anchors.items():
        assert sha(catalog[doc]) == scope[doc]["sha256"], doc
        with pymupdf.open(catalog[doc]) as pdf:
            assert len(pdf) == scope[doc]["pages"]
            texts = {}
            for (page, quote), ids in refs.items():
                assert 1 <= page <= len(pdf) and compact(quote)
                covered.update(ids)
                located.add((doc, page))
                if page not in texts:
                    texts[page] = compact(pdf[page-1].get_text())
                if compact(quote) not in texts[page]:
                    visual_pages.add((doc, page))
                    failures.append((doc, page, sorted(ids)))
    review = HERE / bank["review_file"]
    assert sha(review) == bank["review_sha256"]
    reviewed = read(review)
    assert reviewed["version"] == bank["edition"] and set(reviewed["items"]) == set(questions)
    for origin in bank["origins"].values():
        for p, digest in origin["source_sha256"].items():
            assert sha(ROOT/p) == digest
    checks = Counter()
    groups = Counter()
    for qid, row in reviewed["items"].items():
        q = questions[qid]
        assert row["origin"] == q["origin"] and row["origin"] in bank["origins"]
        assert bool(row.get("prompt_change_reason")) == (qid in revised), qid
        assert [t["turn"] for t in row["turns"]] == list(range(1, len(q["turns"])+1)), qid
        assert all(t["required"] and all(s.strip() for s in t["required"]) for t in row["turns"]), qid
        if q["origin"] == "professional":
            assert all(t.get("example_path") for t in row["turns"]), qid
            checks["open_turns_with_examples"] += len(row["turns"])
        assert bool(row.get("evidence_targets")) == q["cross_study_rubric_without_titles"], qid
        if q["cross_study_rubric_without_titles"]:
            e = row["evidence_targets"]
            assert 2 <= e["minimum_independent_studies"] <= len(set(e["claims"])) == len(e["claims"]), qid
            if qid in pro:
                assert e["claims"] == pro[qid]["evidence_needs"], qid
            else:
                g = gold[qid]
                assert e["minimum_independent_studies"] == g.get("minimum_studies", g.get("min_independent_studies")), qid
                if "roles" in g:
                    assert e["claims"] == [role["need"] for role in g["roles"]], qid
            checks["cross_study_questions"] += 1
            checks["evidence_targets"] += len(e["claims"])
        groups.update(row["topic_overlap"])
        for case in row.get("calculation_checks", []):
            check_calculation(case)
            checks["calculation_checks"] += 1
    assert checks["open_turns_with_examples"] == 67 and checks["cross_study_questions"] == 31
    assert checks["evidence_targets"] == 65 and checks["calculation_checks"] == 12
    assert len(groups) == 17 and min(groups.values()) >= 2
    directory = (HERE / "题库范围审核.md").read_text("utf-8")
    assert sha(HERE / "bank.json") in directory
    assert re.findall(r"^\*\*([^*]+)\*\*　", directory, re.M) == list(questions)
    assert all(t.split("\n\n")[-1] in directory for q in questions.values() for t in q["turns"])
    return dict(questions=len(questions), turns=sum(map(len, originals.values())), revised_questions=len(revised),
                overlap_groups=len(groups), **checks, anchored_questions=len(covered),
                papers=len(anchors), pages=len(located), unique_anchors=sum(map(len,anchors.values())),
                text_exceptions=len(failures), text_exception_pages=len(visual_pages),
                text_exception_questions=sorted({qid for _,_,ids in failures for qid in ids}))


if __name__ == "__main__":
    print(json.dumps(check(), ensure_ascii=False, indent=2))
