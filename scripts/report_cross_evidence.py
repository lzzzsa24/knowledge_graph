"""Publish the completed D64 experiment with separate score corrections and answer changes."""
from collections import Counter, defaultdict
from datetime import date
from html import escape

import grade_standard_benchmark as grader
import publish_standard_benchmark as publisher
from retest_standard_uncited import REVISION as UNCITED, NEW_ID as PREVIOUS
from retest_cross_evidence import OLD, NEW, REV, inputs
from compare_cross_evidence import DEST
from run_standard_benchmark import OUT, PILOT, ROOT, LANES, paired, read


ID = "hb-standard256-v096-d64-evidence-20261206"
LABEL = {"demo":"自建 RAG","native":"RAG-Anything mix"}
PHASES = ("original","regraded","retested")


def changed_points(old,new):
    changes=[]
    for p in grader.POINTS:
        before = [old[j][1][p] for j in grader.JUDGES]
        after = [new[j][1][p] for j in grader.JUDGES]
        if any(a["score"]!=b["score"] for a,b in zip(after,before)):
            changes.append((p,before,after))
    return changes


def rationale(old,new):
    parts=[]
    for p,earlier,later in changed_points(old,new):
        parts.append(f"<h5>{p}</h5>")
        for j,first,last in zip(grader.JUDGES,earlier,later):
            parts.append(f"<p>{j}　{first['score']:g} → {last['score']:g}<br>之前　{escape(first['reason'])}"
                         f"<br>之后　{escape(last['reason'])}</p>")
    return "".join(parts) or "<p>两位评委各分项的技术分均相同。</p>"


def run():
    questions,_,lock=inputs()
    scope=read(ROOT/lock["source_scope_file"])
    ids={q["id"] for q in questions}
    affected={tuple(k) for k in read(OLD/"affected.json")}
    before=publisher.load_grades(OUT)
    updated=publisher.load_grades(OLD)
    after=publisher.load_grades(NEW)
    expected={(ident,lane) for ident in ids for lane in LANES}
    if set(updated)!=affected or set(after)!=expected or len(expected)!=128:
        raise ValueError("尚未完成两套系统的全部复测与受影响原答卷的复评")
    previous=publisher.Archive.model_validate_json((PILOT/f"evaluation/published/{PREVIOUS}.json").read_bytes())
    stats=defaultdict(list)
    pair=Counter()
    pair_by_category=defaultdict(list)
    charts,details={},[]
    common=before|publisher.load_grades(UNCITED)
    rows=[]
    for q in previous.questions:
        values={}
        if q.id not in ids:
            for lane in LANES:
                grade=common[q.id,lane]
                digest=grade["J1"][0]
                review,value=publisher.review_answer(grade,digest,q.id,lane)
                if review!=q.answers[lane].review:
                    raise ValueError(f"此前已发布的分数与评语发生变化 {q.id} {lane}")
                values[lane]=value
        else:
            for lane in LANES:
                key=q.id,lane
                old=grader.collected_answer(*key,OUT)
                new=grader.collected_answer(*key,NEW)
                if not old or not new or old[0]["prompt"]!=new[0]["prompt"] or q.prompt!=new[0]["prompt"]:
                    raise ValueError(f"复测题面发生变化 {key}")
                original=before[key]
                corrected=updated.get(key,original)
                newest=after[key]
                pair_file=read(DEST/q.id/"result.json")
                blind=pair_file["reviews"][lane]
                bind={value["version"]:(k.rsplit("/",1)[1],value["sha256"]) for k,value in pair_file["binding"].items()
                      if value["lane"]==lane}
                if bind["old"][1]!=old[1] or bind["new"][1]!=new[1]:
                    raise ValueError(f"成对复核的答卷版本不匹配 {key}")
                reviewed,a=publisher.review_answer(original,old[1],*key)
                if reviewed!=q.answers[lane].review or old[0]["result"]["answer"]!=q.answers[lane].text:
                    raise ValueError(f"原评或原答卷与实际网页版本不同 {key}")
                _,b=publisher.review_answer(corrected,old[1],*key)
                answer,c=publisher.make_answer(new,scope,newest)
                audit=new[0]["result"].get("retrieval",{}).get("study_evidence",{})
                added={(d,n) for s in audit.get("studies",[]) for _,d,n in s["added"]}
                if answer.diagnostics:
                    pages={(p.doc_id,p.pdf_page) for p in answer.diagnostics.candidate_pages}|added
                    answer.diagnostics.candidate_pages=[publisher.Page(doc_id=d,pdf_page=n) for d,n in sorted(pages)]
                q.answers[lane]=answer
                values[lane]=c
                rows.append(dict(id=q.id,lane=lane,affected=key in affected,
                                 original=a,regraded=b,retested=c,paired_review=blind,check=audit.get("status"),
                                 missing=sum(not s["complete"] for s in audit.get("studies",[])),added=len(added)))
                esc=escape
                details.append(f"<details><summary>{q.id}　{LABEL[lane]}　{a['score']:g} → {b['score']:g} → {c['score']:g} / 4</summary>"
                    f"<h3>{esc(q.prompt)}</h3><p>引用支持　{a['citation']} → {b['citation']} → {c['citation']}</p>"
                    f"<h4>匿名对读</h4><p>旧卷为 {bind['old'][0]}，新卷为 {bind['new'][0]}。{esc(blind['why'])}</p>"
                    f"<p>旧卷原话　{esc(blind['old_quote'])}<br>新卷原话　{esc(blind['new_quote'])}</p>"
                    f"<details><summary>原答卷的评分修正</summary>{rationale(original,corrected)}</details>"
                    f"<h4>原答卷</h4><pre>{esc(old[0]['result']['answer'])}</pre>"
                    f"<h4>复测答卷</h4><pre>{esc(answer.text)}</pre><h4>同一评分口径下的分项变化</h4>"
                    f"{rationale(corrected,newest)}</details>")
        for lane,v in values.items():
            stats[lane,None].append(v)
            stats[lane,q.category].append(v)
        delta=values["native"]["score"]-values["demo"]["score"]
        pair["native" if delta>0 else "demo" if delta<0 else "equal"]+=1
        pair_by_category[q.category].append(delta)
    for lane in LANES:
        branch=[r for r in rows if r["lane"]==lane]
        charts[lane]={k:publisher.summarize([r[k] for r in branch],64) for k in PHASES}
        charts[lane]["affected"]=sum(r["affected"] for r in branch)
        def change(r):
            gap=r["retested"]["score"]-r["regraded"]["score"]
            return "up" if gap>0 else "down" if gap<0 else "equal"
        charts[lane]["answer_changes"]=dict(Counter(change(r) for r in branch))
        charts[lane]["paired_content"]=dict(Counter(r["paired_review"]["verdict"] for r in branch))
    prior=read(publisher.STATIC/f"{PREVIOUS}-scores.json")
    for lane in LANES:
        if charts[lane]["original"]!=prior["by_category"][questions[0]["类别"]][lane]:
            raise ValueError("原始D类汇总与网页不一致")
    previous.info=previous.info.model_copy(update=dict(id=ID,label="混合键合通用基准 256 题 · 跨来源 64 题复测",
            retest_of=PREVIOUS,retested_questions=[q["id"] for q in questions],date=date(2026,12,6)))
    summary={**{k:v for k,v in prior.items() if k!="retest_comparison"},"run_id":ID,
        "routes":{l:publisher.summarize(stats[l,None],256) for l in LANES},
        "by_category":{cat:{l:publisher.summarize(stats[l,cat],len(deltas)) for l in LANES}
                       for cat,deltas in pair_by_category.items()},
        "paired":{"total":sum(pair.values()),**pair},
        "paired_by_category":{cat:{"count":len(ds),"delta":sum(ds)} for cat,ds in pair_by_category.items()},
        "study_evidence_comparison":charts}
    if len(rows)!=128 or sum(pair.values())!=256:
        raise ValueError("复测或整卷归档不全")
    publisher.publish_results(previous,summary)
    paired.product_run.save(REV/"comparison.json",dict(summary=charts,questions=rows))
    report=ROOT/"outputs/hybrid-bonding-benchmark-256/跨来源64题复测对照.html"
    table="".join("<tr><th>"+LABEL[l]+"</th>"+"".join(f"<td>{charts[l][k]['score']:g} / 256</td>" for k in PHASES)+"</tr>" for l in LANES)
    paired_rows="".join("<tr><th>"+LABEL[l]+"</th>"+"".join(f"<td>{charts[l]['paired_content'].get(k,0)}</td>"
        for k in ("new","old","equal","mixed","unclear"))+"</tr>" for l in LANES)
    report.write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>跨来源64题复测对照</title>'
        '<style>body{max-width:64rem;margin:3rem auto;padding:0 1rem;font:16px/1.7 system-ui;color:#202737}h1,h2,h3{line-height:1.45}'
        'td,th{padding:.5rem 1rem;border-bottom:1px solid #bbc6d2}details{border-bottom:1px solid #d0d6dc;padding:.7rem 0}summary{cursor:pointer}'
        'pre{font:inherit;white-space:pre-wrap;background:#f5f7f9;padding:1rem}h5{font-size:1rem}</style>'
        '<h1>跨来源取证与综合 · 64 题</h1><p>216 篇文献。两套系统各答 64 题。每题满分 4 分，取两位评委的均分。'
        '第一步保持答卷原样，只补齐评委看到的同页编号与裁图。第二步在同一评分口径下比较复测答卷。'
        '技术分和引用支持分开记录。独立生成与自动评分均有波动。</p><table><tr><th>系统</th><th>原答原评</th>'
        '<th>原答复评</th><th>新答复评</th></tr>'+table+'</table><h2>匿名对读的技术内容变化</h2>'
        '<p>GPT-6.2 Sol Medium 在不知道版本、路线和分数的条件下，对照原页及裁图阅读同题的两份答卷。'
        '每题保留双方可逐字匹配的原话。新增可核实的实测事实或纠正影响结论的错误，才判一方更好。</p>'
        '<table><tr><th>系统</th><th>新卷更好</th><th>旧卷更好</th><th>基本相当</th><th>互有得失</th><th>难以判定</th></tr>'
        +paired_rows+'</table><h2>逐题对照</h2>'+''.join(details)+'</html>',encoding="utf-8")
    print(report,flush=True)


if __name__=="__main__":
    run()
