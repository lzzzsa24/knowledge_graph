"""Review archived turns locally. Keep answer digests and original per-turn rubrics together."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
import sys
from collections import defaultdict

from build_question_catalog import PRIVATE, PUB, BENCH, OUT, read

DEST = PRIVATE/"catalog_page_retest_20261201"
EARLY = BENCH/"rag_formal_evaluation/native_20261122"


def reviews():
    catalog={r["id"]:r for r in read(OUT)["questions"]}
    batches={}
    early={r["id"]:r["sol_high"][0] for r in read(EARLY/"judgments.json")}
    early_reference={r["id"]:r for r in read(EARLY.parent/"small_20261122/review.json")["cases"]}
    rows=[]
    for case in read(DEST/"selection.json"):
        qid, batch = case["id"],case["baseline"]
        if batch not in batches and batch!="sol-high-dev10":
            batches[batch]={r["id"]:r for r in read(PUB/(batch+".json"))["questions"]}
        for n,prompt in enumerate(case["turns"],1):
            key=catalog[qid]["key"]
            rubric=key[n-1] if len(key)>=n else ""
            if batch=="sol-high-dev10":
                rule=early_reference[qid]
                expected={tuple(p) for p in rule["pages"]}
                old_pages={(d,p) for _,d,p in read(EARLY/"answers"/(qid+".json"))["trace"]["pages"]}
                old_label={"pass":"complete","partial":"partial","fail":"failed"}.get(early[qid],early[qid])
                if not rubric:
                    rubric=str(rule)
            else:
                q=batches[batch][qid]
                t=[q,*q.get("followups",[])][n-1]
                old=t.get("retries",{}).get("native",t["answers"]["native"])
                expected={(p["doc_id"],p["pdf_page"]) for p in t.get("references",[])}
                old_pages={(p["doc_id"],p["pdf_page"]) for p in (old.get("diagnostics") or {}).get("candidate_pages",[])}
                old_label=(old.get("review") or {}).get("content","ungraded")
                if old.get("text")=="已发布索引中未找到可以核对原文短引的 PDF 页。":
                    old_label="no_answer"
            name=f"{qid}.{n}"
            rows.append(dict(id=qid,name=name,baseline=old_label,rule=rubric,prompt=prompt,
                             expected=expected,old_pages=old_pages,control=case["reasons"]==["原本答全的回归对照"]))
    return rows


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mark",action="store_true")
    parser.add_argument("--limit",type=int,default=8)
    parser.add_argument("--report",action="store_true")
    parser.add_argument("--baseline",action="store_true")
    args=parser.parse_args()
    rows=reviews()
    if args.baseline:
        snapshot={r["name"]:r["baseline"] for r in rows}
        target=DEST/"baseline_verdicts.json"
        if target.exists() and read(target)!=snapshot:
            raise ValueError("Previously frozen baseline differs")
        if not target.exists():
            target.write_text(json.dumps(snapshot,ensure_ascii=False,indent=1),encoding="utf8")
        return
    if args.report:
        report(rows)
        return
    if args.mark:
        grades=json.load(sys.stdin)
        known={r["name"] for r in rows}
        for name,prefix,score,note in grades:
            assert name in known and type(score) is int and score in (0,1,2) and note.strip()
            path=DEST/"answers"/(name+".json"); digest=sha256(path.read_bytes()).hexdigest()
            assert len(prefix)>=8 and digest.startswith(prefix)
            target=DEST/"review"/path.name
            target.parent.mkdir(exist_ok=True)
            record=dict(source_sha256=digest,score=score,reason=note)
            if target.exists():
                assert read(target)==record
            else:
                temp=target.with_suffix(".tmp")
                temp.write_text(json.dumps(record,ensure_ascii=False),encoding="utf8")
                temp.replace(target)
        return
    pending=[]
    for r in rows:
        f=DEST/"answers"/(r["name"]+".json")
        if f.is_file() and not (DEST/"review"/f.name).is_file():
            pending.append((r,f))
    print("awaiting review",len(pending))
    for r,f in pending[:args.limit]:
        record=read(f)
        print(r["name"],sha256(f.read_bytes()).hexdigest()[:12],r["prompt"].split("\n\n")[-1])
        print("依据",r["rule"])
        print("本次",record["result"]["answer"])


def report(rows):
    cases={q["id"]:q for q in read(DEST/"selection.json")}
    catalog={q["id"]:q for q in read(OUT)["questions"]}
    turns=defaultdict(list)
    reference_turns=[]
    for row in rows:
        name=row["name"]+".json"
        path=DEST/"answers"/name
        review=DEST/"review"/name
        rec=read(path) if path.exists() else None
        g=read(review) if review.exists() else None
        if g:
            assert sha256(path.read_bytes()).hexdigest()==g["source_sha256"]
        res=rec["result"] if rec else {}
        if rec and row["expected"]:
            expected=row["expected"]
            seen={(d,p) for _,d,p in rec["trace"].get("pages",[])}
            reference_turns.append((expected,row["old_pages"],seen))
        turns[row["id"]].append(dict(previous=row["baseline"],new=g["score"] if g else None,
              received=bool(rec),located=res.get("retrieval",{}).get("pages",0),
              quotes=sum(bool(s.get("verified_quote")) for s in res.get("sources",[])),
              visuals=sum(bool(s.get("visual")) for s in res.get("sources",[]))))
    def stats(ids):
        selected=[turns[k] for k in ids]
        paired=[rs for rs in selected if all(r["new"] is not None for r in rs)]
        gradeable=[(min({"complete":2,"partial":1,"failed":0}[r["previous"]] for r in rs),
                    min(r["new"] for r in rs)) for rs in paired
                   if all(r["previous"] in ("complete","partial","failed") for r in rs)]
        return dict(selected=len(selected),answered=sum(all(r["received"] for r in rs) for rs in selected),
                    reviewed=len(paired),old_complete=sum(all(r["previous"]=="complete" for r in rs) for rs in paired),
                    new_complete=sum(all(r["new"]==2 for r in rs) for rs in paired),
                    new_partial=sum(min(r["new"] for r in rs)==1 for rs in paired),
                    new_failed=sum(min(r["new"] for r in rs)==0 for rs in paired),
                    old_no_answer=sum(any(r["previous"]=="no_answer" for r in rs) for rs in paired),
                    improved=sum(a<b for a,b in gradeable),unchanged=sum(a==b for a,b in gradeable),
                    declined=sum(a>b for a,b in gradeable))
    def evidence_counts(position):
        counts=dict(any_page=0,all_pages=0,pages_hit=0,reference_pages=0,
                    multi_document_turns=0,all_reference_documents=0)
        for item in reference_turns:
            expected, seen=item[0],item[position]
            counts["any_page"]+=bool(expected & seen)
            counts["all_pages"]+=expected <= seen
            counts["pages_hit"]+=len(expected & seen)
            counts["reference_pages"]+=len(expected)
            docs={d for d,p in expected}
            if len(docs)>1:
                counts["multi_document_turns"]+=1
                counts["all_reference_documents"]+=docs <= {d for d,p in seen}
        return counts
    data=dict(overall=stats(cases), affected=stats(k for k,q in cases.items() if q["reasons"]!=["原本答全的回归对照"]),
              controls=stats(k for k,q in cases.items() if q["reasons"]==["原本答全的回归对照"]),
              by_scope={size:stats(k for k,q in cases.items() if q["scope"]==size) for size in (93,216)},
              by_ability={ability:stats(k for k in cases if catalog[k]["ability"]==ability)
                         for ability in sorted({catalog[k]["ability"] for k in cases})},
              turns=len(rows),returned=sum(r["received"] for rs in turns.values() for r in rs),
              graded=sum(r["new"] is not None for rs in turns.values() for r in rs),
              reference_coverage=dict(paired_turns=len(reference_turns),before=evidence_counts(1),after=evidence_counts(2)),
              page_located_turns=sum(r["located"]>0 for rs in turns.values() for r in rs),
              has_matched_quote_turns=sum(r["quotes"]>0 for rs in turns.values() for r in rs),
              visual_citation_turns=sum(r["visuals"]>0 for rs in turns.values() for r in rs))
    (DEST/"summary.json").write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")
    title="定向复测报告" if data["graded"]==len(rows) else "定向复测进度"
    lines=[f"# RAG-Anything {title}","",
           f"截至 {datetime.now():%Y-%m-%d %H:%M}，{len(cases)} 道入选题共 {len(rows)} 轮。"
           f"已收到 {data['returned']} 轮，完成技术评阅 {data['graded']} 轮。","",
           "同一题沿用原题面、订阅模型 GPT-6.2 Sol High 和原文献范围。各轮以答案中实际给出的技术内容评分，多轮题以最低一轮计。","",
           "| 题目 | 入选 | 已评完 | 上次答全 | 本次答全 | 本次部分答对 | 本次未答对 |",
           "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for label,key in [("历史问题题目","affected"),("原本答全的对照题","controls"),("总计","overall")]:
        s=data[key]
        lines.append(f"| {label} | {s['selected']} | {s['reviewed']} | {s['old_complete']} | {s['new_complete']} | {s['new_partial']} | {s['new_failed']} |")
    paired=data["reference_coverage"]
    overall=data["overall"]
    lines.extend(["","表中上次与本次的成绩均只统计已经完成所有轮次评阅的同一组题目。"
                  f"两次都有正文且可比较技术得分的题目中，{overall['improved']} 题提高，"
                  f"{overall['unchanged']} 题持平，{overall['declined']} 题下降。"
                  f"原先至少一轮没有正文的题目另计 {overall['old_no_answer']} 道。","",
                  f"在有参考页且已经返回的 {paired['paired_turns']} 轮中，候选证据至少命中一张参考页的轮数"
                  f"由 {paired['before']['any_page']} 变为 {paired['after']['any_page']}。"
                  f"本次 {data['has_matched_quote_turns']} 轮含可逐字匹配的引文。"
                  "参考页命中衡量检索覆盖，正文技术得分单独计算。","",
                  "样本以历史问题题目为主，另含每个能力类别一道原本答全的对照题。上述成绩仅代表入选子集。",""])
    (DEST/"定向复测报告.md").write_text("\n".join(lines),encoding="utf8")
    print(json.dumps(data,ensure_ascii=False))


if __name__=="__main__":
    main()
