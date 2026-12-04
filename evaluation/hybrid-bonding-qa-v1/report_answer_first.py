"""Summarize only complete three-way pilot checkpoints; elapsed generation and citation times are separate."""
from collections import Counter
from statistics import mean,median
from pathlib import Path
from urllib.parse import quote as urlpart
from review_answer_first import BASE, DIRECT, HERE, OUT, LANES, read, save, inputs, unmark
from answer_first import TIMING_IDS

def grades(q,aspect):
    path=OUT/"grades"/aspect
    votes=[read(path/f"{q['id']}.{i}.json")["votes"] for i in [1,2]]
    if any([v["verdict"] for v in votes[0][k]]!=[v["verdict"] for v in votes[1][k]] for k in LANES):
        votes.append(read(path/f"{q['id']}.3.json")["votes"])
    result={}
    for k in LANES:
        ts=[]
        for i in range(len(q["turns"])):
            c=Counter(v[k][i]["verdict"] for v in votes); top,n=c.most_common(1)[0]
            ts.append(top if n>len(votes)/2 else "unknown")
        result[k]=ts
    return result

def main(answers_only=False):
    qs,_,_=inputs()
    rows=[];parts=["# 30 题三种问答流程的答卷","同一版 216 篇文献。试验版正文和关联结果分别保存。"]
    for q in qs:
        qid=q["id"]
        if not answers_only:
            core=grades(q,"core");support=grades(q,"support")
        parts.append("## "+qid+"　"+q["section"])
        turns=[]
        for i,prompt in enumerate(q["turns"],1):
            name=f"{qid}.{i}.json"
            a=read(BASE/"answers/native"/name);b=read(DIRECT/"answers"/name);n=read(OUT/"answers"/name);c=read(OUT/"citations"/name)
            texts=dict(application=a["result"]["answer"],direct=b["answer"],deferred=n["answer"])
            parts.append("**提问**\n\n"+prompt)
            for lane,label in [("direct","原生直答"),("application","现行接入版"),("deferred","先回答版")]:
                parts.extend(["### "+label,texts[lane]])
            sr={r["id"]:r for r in c["sources"]}; shown=[]
            for l in c["links"]:
                s=sr[l["id"]];quote=l.get("quote") or l.get("cell_record") or "对应裁图"
                doc=urlpart(s["doc_id"],safe="")
                pdf_page=f"[PDF 第 {s['pdf_page']} 页](http://127.0.0.1:8600/api/papers/{doc}/pages/{s['pdf_page']}.png)"
                visual=s.get("visual",{})
                crop=""
                if visual.get("digest"):
                    crop=f" · [对应裁图](http://127.0.0.1:8600/api/native/documents/{doc}/regions/{visual['digest']}.png)"
                shown.append(f"- 第 {l['n']} 句 · {s['title']} · {pdf_page}{crop} · {quote}")
            parts.extend(["本轮后台关联的原页", "\n".join(shown) or "没有成功关联的原页。"])
            if answers_only:
                continue
            turns.append(dict(core={k:core[k][i-1] for k in LANES},support={k:support[k][i-1] for k in LANES},
                              direct=b["seconds"],application=a["seconds"],body=n["seconds"],links=c["seconds"],
                              accepted=len(c["links"]),unmatched=len(c["rejected"])))
        rows.append(dict(id=qid,group=q["section"],turns=turns))
    (OUT/"三版逐题答卷.md").write_text("\n\n".join(parts)+"\n",encoding="utf-8")
    if answers_only:
        return
    lines=["# 先回答、后台核验的 30 题对照","",
           "同一代 216 篇索引、同一版 30 题和 GPT-6.2 Sol High，共 38 轮。两组旧答卷直接取自归档。试验版重放原接入版实际交给模型的检索上下文、原页、图片与单元格，只更换答题指令及短引核验时间；追问沿用本路线的前一轮回答。",
           "","| 路线 | 全部轮次核心均答对的题数 / 30 | 核心答对轮数 / 38 | 引用全支撑轮数 / 38 |","|---|---:|---:|---:|"]
    totals={};allturns=[t for r in rows for t in r["turns"]]
    for lane,title in [("direct","原生直答"),("application","现行接入"),("deferred","先回答")]:
        allcore=Counter(t["core"][lane] for t in allturns);allsup=Counter(t["support"][lane] for t in allturns)
        full=sum(all(t["core"][lane]=="correct" for t in r["turns"]) for r in rows)
        totals[lane]=dict(questions=full,core=allcore,support=allsup)
        lines.append(f"| {title} | {full} | {allcore['correct']} | {allsup['all']} |")
    lines+=["","| 使用情形 | 题数 | 原生核心答对 | 现行核心答对 | 先回答核心答对 |",
            "|---|---:|---:|---:|---:|"]
    for group in dict.fromkeys(r["group"] for r in rows):
        group_rows=[r for r in rows if r["group"]==group]
        counts=[sum(all(t["core"][k]=="correct" for t in r["turns"]) for r in group_rows)
                for k in ("direct","application","deferred")]
        lines.append("| "+" | ".join(map(str,[group,len(group_rows),*counts]))+" |")
    transitions=Counter()
    for r in rows:
        old=all(t["core"]["application"]=="correct" for t in r["turns"])
        new=all(t["core"]["deferred"]=="correct" for t in r["turns"])
        transitions[old,new]+=1
    lines+=["",f"与现行接入版逐题配对，双方核心均答对 {transitions[True,True]} 题，仅先回答版答对 {transitions[False,True]} 题，仅现行接入版答对 {transitions[True,False]} 题，两者都未达答全 {transitions[False,False]} 题。待定依旧列入逐题表。"]
    bodymean=mean(sum(t['body'] for t in r['turns']) for r in rows)
    checksmean=mean(sum(t['links'] for t in r['turns']) for r in rows)
    lines+=["",f"已备好检索上下文后，试验版平均每题正文生成 {bodymean:.1f} 秒，随后后台核验平均 {checksmean:.1f} 秒。正文和引用可以分两次显示；计算方式为各轮成功调用的用时合计除以 30，包含请求发出后模型服务内的等待，未计重新检索、任务提交前排队及浏览器传输渲染。",""]
    timing=[read(OUT/"timing"/(qid+".1.json")) for qid in TIMING_IDS if (OUT/"timing"/(qid+".1.json")).exists()]
    if len(timing) != len(TIMING_IDS):
        raise RuntimeError("The six paired timing controls are incomplete")
    if timing:
        av={k:mean(t["arms"][k]["seconds"] for t in timing) for k in ("deferred","inline")}
        lines.append(f"另在 {len(timing)} 道单轮题上交替顺序、串行重放相同输入，测得正文生成阶段的算术平均：带短引 {av['inline']:.1f} 秒，先写正文 {av['deferred']:.1f} 秒。旧版短引校正可能产生额外等待。")
        lines+=["","| 交替计时单轮题 | 先执行 | 现行生成（秒） | 先写正文（秒） |",
                "|---|---|---:|---:|"]
        for qid,t in zip(TIMING_IDS,timing,strict=True):
            lines.append(f"| {qid} | {t['order'][0]} | {t['arms']['inline']['seconds']:.1f} | {t['arms']['deferred']['seconds']:.1f} |")
    baseline=read(DIRECT/"comparison.json")["totals"]
    lines+=["",f"历史端到端每题算术平均为原生 {baseline['direct']['mean_question']:.2f} 秒、现行 {baseline['application']['mean_question']:.2f} 秒。历史运行时段和并发不同，不能与已缓存证据的生成时间直接相减。此次曾观察到订阅请求 429 并发生 600 秒超时；正文用时统计来自成功调用，已放弃的尝试另计。"]
    lines+=["","技术评阅先隐藏来源标记并只看正文，对专业开放题按核心任务判分。另做原页引用评阅，核对陈述和实际可定位证据。两次匿名评阅有分歧时再评一次。该口径与历史的逐项答全率有区别。","",
            "逐题差异（正确 / 部分 / 错误 / 待定）","","| 题号 | 原生 | 现行 | 先回答 |","|---|---|---|---|"]
    for r in rows:
        verdicts={"correct":"正确","partial":"部分","wrong":"错误","unknown":"待定"}
        vals=[" / ".join(verdicts[t["core"][k]] for t in r["turns"]) for k in ("direct","application","deferred")]
        lines.append("| "+" | ".join([r["id"],*vals])+" |")
    shifts=Counter((t["support"]["application"],t["support"]["deferred"]) for t in allturns)
    lines+=["","## 解释",
            f"逐轮配对后，{shifts['all','some']} 轮从核心事实均获引文支持降为部分支持，{shifts['some','all']} 轮从部分支持升为全部支持。先回答版在每轮至少找到了一项支持；精确定位页或短引仍不足以证明整句。",
            "例如 HB26-H076 正确还原了两组小芯片的连接良率。后台关联覆盖了 1 mm 芯片的 751/757 与六个排除位点，但 0.4 mm 芯片的 758/760 和 99.7% 缺少对应引用。",
            "这 30 题中，两种接入方式的技术结论逐题评阅一致。六题计时支持先显示正文更快，但后台补引的全支撑轮数更少。本轮保留试验入口。若进一步改进，可在答案生成时保留每条关键事实的来源编号，逐字短引和页内定位延后核验，再观察引用支撑是否恢复。","",
            "[三版逐题答卷](三版逐题答卷.md)"]
    (OUT/"对照结果.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    save(OUT/"comparison.json",dict(totals=totals,rows=rows,body_seconds_per_question=bodymean,
                                    linking_seconds_per_question=checksmean,timing=timing))
    print(totals)
if __name__=="__main__":
    import argparse
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--answers-only",action="store_true")
    main(cli.parse_args().answers_only)

