"""Build one public question index. Historical replies remain in their frozen archives."""
from collections import Counter
import json
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "pilot"
BENCH = PILOT / "benchmarks"
PUB = PILOT / "evaluation/published"
PRIVATE = PILOT / "evaluation/private"
STATIC = ROOT / "web/static/evaluation"
FULL = "hb216-20261201"
OPEN = "professional-v1-20261201"
LEGACY = "architecture60-20261122"
OUT = STATIC / "catalog-v1.json"


def read(path):
    return json.loads(path.read_bytes())


CLASSES = {
    "原理与机理": ["解释机理", "基础解释", "fact"],
    "工艺与实验方法": ["重构实验方法", "实验与方法", "experimental_method"],
    "条件与结果对照": ["对照条件与结果", "units_conditions"],
    "定量推理与换算": ["定量推理", "数值与换算", "quantitative", "题内数据"],
    "图表与公式解读": ["读图表或公式", "图表与读图", "table_caption"],
    "研究与证据定位": ["不点名找研究", "source_discovery", "原页查证"],
    "跨文献综合": ["工程跨文献", "跨文献综合", "cross_document", "cross_paper"],
    "证据边界与冲突": ["判断证据边界", "证据边界", "evidence_boundary", "source_authority", "conflict", "insufficient"],
    "工程决策与诊断": ["工程判断", "开放决策", "条件不明", "工程应用", "解释或决策"],
    "多轮条件推理": ["多轮追问", "multi_turn"],
}
ABILITY = {alias:key for key, values in CLASSES.items() for alias in [key,*values]}
TOPICS = {
    "抛光与表面形貌": r"CMP|抛光|凹陷|粗糙|平坦|形貌|roughness|dishing|polish",
    "清洗与表面活化": r"清洗|活化|污染|等待时间|plasma|activation|cleaning",
    "对准与结构力学": r"对准|套刻|翘曲|变形|刚度|节距|应力|拾取|载片|减薄|warpage|alignment|pitch",
    "失效与可靠性": r"寿命|失效|老化|热循环|可靠性|温循|疲劳|reliability|cycling|lifetime",
    "计量与缺陷表征": r"空洞|缺陷|检测|量测|断裂能|剪切|测量|计量|inspection|void|metrology",
    "电学与热传输": r"互连电学|电阻|载流|电迁移|导通|散热|热扩散|resistance|current|electrical",
    "材料与界面": r"材料|介质|氧化|界面|退火|热预算|晶粒|扩散|钝化|组织|interface|anneal|passivation",
    "制造与应用": r"制造|成本|良率|工艺路线|量产|集成|方案|应用|封装|器件|yield|integration",
}


def topic(label, prompt):
    for text in (label, prompt.split("\n\n")[-1]):
        if text:
            for name, pattern in TOPICS.items():
                if re.search(pattern, text, re.I):
                    return name
    return "键合原理与技术概况"


def normalized(turns):
    return tuple(" ".join(unicodedata.normalize("NFKC", x).split()).casefold() for x in turns)


def build():
    rows, by_text, by_id = [], {}, {}

    def add(qid, turns, ability, subject="", language="zh", status="备用", key=None, route=None, **metadata):
        identity = normalized(turns)
        existing = by_id.get(qid) or by_text.get(identity)
        if existing:
            if normalized(existing["turns"]) != identity:
                raise ValueError(f"Same ID, different question: {qid}")
            if qid != existing["id"] and qid not in existing["aliases"]:
                existing["aliases"].append(qid)
            if route and route not in existing["results"]:
                existing["results"].append(route)
            return existing
        row = dict(id=qid, turns=turns, ability=ABILITY[ability], topic=topic(subject, turns[0]),
                   subject=subject, language=language, status=status, aliases=[], results=[route] if route else [],
                   key=key or [], **metadata)
        by_text[identity] = by_id[qid] = row
        rows.append(row)
        return row

    hkey = read(PRIVATE / "hb_216_20261201/grading_key.json")
    pkey = read(ROOT / "evaluation/professional-v1/grading_key.json")["items"]
    for run_id in (FULL, OPEN, LEGACY):
        for q in read(PUB / (run_id + ".json"))["questions"]:
            qid = q["id"]
            turns = [q, *q.get("followups", [])]
            ability, subject = q["category"], ""
            if run_id == FULL:
                rule = hkey[qid]
                subject = rule.get("domain") or rule.get("topic", "")
            if run_id == OPEN:
                subject = ability
                n = int(qid.split("-")[1])
                if pkey[qid]["mode"] == "跨文献综合":
                    ability = "跨文献综合"
                elif n in (3,4,7,8,16,23,31,40,47):
                    ability = "工程判断"
                elif n in (6,17,18,24,33,34,36,37):
                    ability = "重构实验方法"
                elif n in (38,39,48):
                    ability = "判断证据边界"
                else:
                    ability = "解释机理"
            add(qid,[t["prompt"] for t in turns],ability,subject,q["language"],"已评测",
                [t.get("reference_answer") or "" for t in turns],run_id)

    for name in ("architecture60-cross-retest", "architecture60-mix-repeat", OPEN+"-page-retest","hb216-h005-graph-retest"):
        arc = read(PUB / (name+".json"))
        for q in arc["questions"]:
            if name.endswith("-page-retest") and not any(t.get("retries") for t in [q,*q.get("followups",[])]):
                continue
            by_id[q["id"]]["results"].append(name)

    practical = read(ROOT / "evaluation/practical-v1/grading_key.json")["items"]
    for q in read(STATIC/"practical-v1.json"):
        k = practical[q["id"]]
        ability = "基础解释" if q["group"]=="入门与日常解释" else k["mode"]
        add(q["id"],q["turns"],ability,q["group"],key=["\n".join(t["required"]) for t in k["turns"]])
    for q in read(ROOT/"evaluation/development_seed.json")["items"]:
        add(q["id"],[t["prompt"] for t in q["turns"]],q["category"], language=q["language"],
            key=["\n".join(c["expected"] for c in t["criteria"]) for t in q["turns"]])

    frozen = BENCH/"rag_comparison_20261116/frozen"
    small = BENCH/"rag_formal_evaluation/small_20261122"
    small_ids = {q["id"] for q in read(small/"questions.json")}
    for split in ("dev","regression"):
        gold = {x["id"]:x for x in read(frozen/f"gold.{split}.json")}
        for q in read(frozen/f"questions.{split}.json"):
            add(q["id"],[q["question"]],q["category"],key=["\n".join(gold[q["id"]]["required_facts"])],
                status="已有实验记录" if q["id"] in small_ids else "开发题")
    for q in read(small/"questions.json"):
        if q["id"] not in by_id:
            add(q["id"],[q["question"]],"跨文献综合",status="已有实验记录")
    for i,q in enumerate(read(BENCH/"framework/session_bridge_01/questions.json"),1):
        add("BRIDGE-"+q["id"].upper(),[q["question"]],["工艺与实验方法","条件与结果对照","证据边界与冲突"][i-1],status="已有实验记录")
    for f in sorted((BENCH/"gao_adeia_raw_20261118/retrieved_pages_qa").glob("Q*.request.json")):
        q=read(f)
        add("RAW-"+q["case_id"],[q["question"]],"跨文献综合" if q["case_id"] == "Q2" else "条件与结果对照",status="已有实验记录")
    for i,(qid,prompt) in enumerate(read(BENCH/"three_raw_sol_1017_20261119/sol/contract.json")["questions"].items()):
        add("RAW3-"+qid,[prompt],["定量推理","图表与读图","重构实验方法","判断证据边界","图表与读图"][i],status="已有实验记录")
    for row in rows:
        records = []
        for qid in [row["id"], *row["aliases"]]:
            if qid in small_ids:
                old = read(small.parent/"native_20261122/sol_high"/(qid+".json"))
                records.append(("订阅模型原答",old.get("result",{}).get("answer") or old.get("error")))
            elif qid.startswith("RAW3-"):
                records.append(("三文献图文问答",read(BENCH/"three_raw_sol_1017_20261119/sol"/(qid[5:]+".json"))["answer"]))
            elif qid.startswith("RAW-"):
                records.append(("原页问答",read(BENCH/"gao_adeia_raw_20261118/retrieved_pages_qa"/(qid[4:]+".result.json"))["answer"]))
            elif qid.startswith("BRIDGE-"):
                records.append(("框架试点原答",read(BENCH/"framework/session_bridge_01/queries"/(qid[7:].lower()+".result.json"))["answer"]))
        if records:
            row["prior"] = [dict(label=l,text=t) for l,t in records if isinstance(t,str) and t]
    # The abstract and conclusion of imec_01 both answer A31's temperature question.
    by_id["A31"]["key"][0] += (" 同一论文 PDF 第 5 页结论还报告，多种焊盘在低于 200 °C 时的指数为 11–16。"
                                "题面未限定摘要，准确说明这组结果也可得分。")
    sealed = read(frozen/"manifest.json")["question_category_counts"]["heldout"]
    return dict(questions=sorted(rows, key=lambda r:(r["ability"],r["topic"],r["id"])),
                sealed={ABILITY[k]:v for k,v in sealed.items()}, sealed_count=sum(sealed.values()))


if __name__ == "__main__":
    data = build()
    OUT.write_text(json.dumps(data,ensure_ascii=False,indent=1)+"\n",encoding="utf8")
    print(len(data["questions"]), Counter(r["ability"] for r in data["questions"]), "sealed",data["sealed_count"])
