"""Summarize paired, blind support reviews of fixed answers and separately report page recovery."""
from collections import Counter
from hashlib import sha256

from citation_replay import BASE, OLD, OUT, inputs, read, save


def consensus(votes):
    counts = Counter(x["verdict"] for x in votes)
    v,n = counts.most_common(1)[0]
    return v if n > len(votes) / 2 else "unknown"


def main():
    qs, _, _ = inputs()
    history = {}
    for q in read(OLD/"comparison.json")["rows"]:
        for i,(grade,core) in enumerate(zip(q["support"],q["core"]),1):
            history[f"{q['id']}.{i}"] = (grade["anchored"],core["anchored"])
    gaps = {r["id"]:r for r in read(OLD/"26轮逐项归因与核验回放.json")["cases"]}
    counts = Counter()
    old_counts, new_counts, shift, historical_shift = Counter(),Counter(),Counter(),Counter()
    groups,rows = {},[]
    for q in qs:
        grades = [read(f)["votes"] for n in (1,2,3) if (f:=OUT/"grades/support"/f"{q['id']}.{n}.json").exists()]
        assert len(grades)>=2
        if any([x["verdict"] for x in grades[0][k]]!=[x["verdict"] for x in grades[1][k]] for k in ("old","new")):
            assert len(grades)==3
        for n,prompt in enumerate(q["turns"],1):
            key = f"{q['id']}.{n}"
            name = key + ".json"
            prev,core = history[key]
            row = dict(id=key, question=prompt, historical=prev, core=core)
            for lane in ("old","new"):
                votes = [g[lane][n-1] for g in grades]
                row[lane] = consensus(votes)
                row[lane+"_votes"] = votes
            old_counts[row["old"]]+=1
            new_counts[row["new"]]+=1
            shift[row["old"]+"→"+row["new"]]+=1
            historical_shift[prev+"→"+row["new"]]+=1
            cur=read(OUT/"citations"/name)
            a=read(OLD/"answers"/name)
            assert not cur["warnings"] and cur["body_sha256"] == sha256(a["answer"].encode()).hexdigest()
            refs={s["id"]:s for s in cur["sources"]}
            original={(doc,pg) for _,doc,pg in read(BASE/"answers/native"/name)["trace"]["pages"]}
            refs_used={(p["doc_id"],p["pdf_page"]) for p in refs.values()}
            row["added"] = cur["added"]
            row["extra_pages_with_evidence"] = sorted(refs_used-original)
            row["supplements"] = sum(bool(l.get("supplement")) for l in cur["links"])
            row["advice"] = len(cur["advice"])
            row["seconds"] = sum(x["seconds"] for x in cur["stats"])
            row["group"] = gaps.get(key,{}).get("group")
            if row["group"]:
                group=groups.setdefault(row["group"],Counter())
                group[row["new"]]+=1
                target={(p["doc_id"],p["pdf_page"]) for p in gaps[key]["direct_pages"]}-original
                if target:
                    row["previously_identified_extra_page_found"]=bool(target & refs_used)
                    counts["turns_with_reference_outside"]+=1
                    counts["turns_found_reference_outside"]+=bool(target & refs_used)
            counts["extra_pages"]+=cur["added"]
            counts["extra_pages_used"]+=len(refs_used-original)
            counts["turns_added"]+=bool(cur["added"])
            counts["turns_added_used"]+=bool(refs_used-original)
            counts["turns_with_supplement"]+=bool(row["supplements"])
            counts["turns_with_advice"]+=bool(cur["advice"])
            counts["post_seconds"]+=row["seconds"]
            counts["old_post_seconds"]+=read(OLD/"citations"/name)["model_seconds"]
            counts["turns_image_stage"]+=any(s["stage"]=="citation_page_images" for s in cur["stats"])
            for l in cur["links"]:
                if l.get("region"):
                    counts[l["region"]["kind"]+"_region_links"]+=1
                if l.get("cell"): counts["cell_links"]+=1
                if l.get("supplement"): counts["supplement_links"]+=1
            rows.append(row)
    assert len(rows)==38
    numeric=read(OUT/"quote_replay.json")["counts"]
    totals=dict(turns=len(rows),questions=len(qs),historical=dict(Counter(x["historical"] for x in rows)),
                old=old_counts,new=new_counts,shift=shift,historical_to_new=historical_shift,groups=groups,
                telemetry=counts,original_quotes=numeric)
    save(OUT/"comparison.json",dict(totals=totals,rows=rows))
    lines=["# 固定 38 轮正文的引用补证复测","",
           "216 篇已发布文献，索引第 124 代。30 题共 38 轮，沿用上轮原始正文和首轮检索资料。核对和评阅均用订阅模型 GPT-6.2 Sol High。两次匿名评阅，有分歧的题再评一次。只统计能够支撑原答案的来源。单独展示的补充说明和工程建议标签均不提高原答案得分。","",
           "|证据支持程度|上次公布|这次重评旧版|新版|","|---|---:|---:|---:|"]
    for verdict,cn in (("all","全部核心事实"),("some","部分核心事实"),("none","无直接支持"),("unknown","评阅未达成多数"),("na","无需取证")):
        lines.append(f"|{cn}|{totals['historical'].get(verdict,0)}|{old_counts[verdict]}|{new_counts[verdict]}|")
    lines+=["","## 这次同场评阅的逐轮变化","", "|旧版 → 新版|轮数|","|---|---:|"]+[f"|{k}|{v}|" for k,v in sorted(shift.items())]
    lines+=["","|前次 26 轮归因|本次全部支撑|本次部分支撑|其他|","|---|---:|---:|---:|"]
    for group,g in groups.items():
        label={"在页":"候选已有页","并存":"页内漏认及漏页同时出现","漏页":"缺少候选页","建议":"工程建议"}[group]
        lines.append(f"|{label}|{g['all']}|{g['some']}|{sum(g.values())-g['all']-g['some']}|")
    lines+=["","## 证据与时间","",
           f"- 按相同的原始短引重放，找回 {numeric['recovered']}/{numeric['original_rejections']} 条先前被拒材料。原先通过的 {numeric['accepted_original_quotes']} 条文字短引中丢失 {numeric.get('accepted_quotes_lost',0)} 条。改一位数字的 {numeric['numeric_controls']} 个反例中误收 {numeric['false_accepts']} 条。",
           f"- {counts['turns_added']} 轮启动了定向补页，合计新增 {counts['extra_pages']} 个候选物理页，其中 {counts['extra_pages_used']} 页形成了证据，分布在 {counts['turns_added_used']} 轮。同一页在不同轮次分别计数。",
           f"- 对前次已定位到候选外直接证据的 {counts['turns_with_reference_outside']} 轮，新版在 {counts['turns_found_reference_outside']} 轮实际引用了至少一张先前点名的候选外页。其他可替代原页需要按结论另判。",
           f"- 接受的读图记录中有 {counts['page_region_links']} 条标出整页内的位置，{counts['crop_region_links']} 条标出裁图内的位置。{counts['cell_links']} 条给出核对的表格行、列及值。{counts['turns_with_supplement']} 轮另列补充事实，{counts['turns_with_advice']} 轮另列工程建议依据和条件。",
           f"- 逐轮核验成功调用时长相加再除以 38，旧版 {counts['old_post_seconds']/38:.1f} 秒/轮，新版 {counts['post_seconds']/38:.1f} 秒/轮。两批运行时段不同，均在正文生成后，不含检索、评分及失败重试。",
           "","## 每轮结果","","|题号·轮次|历史|本次旧版|新版|新增候选页|新版多数意见举例|","|---|---|---|---|---:|---|"]
    examples = []
    for key in ("PRO-010.1", "HB26-X005.1"):
        result = read(OUT/"citations"/(key+".json"))
        sources = {s["id"]:s for s in result["sources"]}
        for link in result["links"]:
            region = link.get("region", {})
            if key == "PRO-010.1":
                if "图 8(a)" not in region.get("label", "") or not any(x in region.get("readout", "") for x in ("5.6","2.7")):
                    continue
                detail = region["label"] + "，" + region["readout"]
            else:
                if not link.get("supplement"):
                    continue
                detail = link["supplement"] + " 原文为 “" + (link.get("quote") or "") + "”"
            ref = sources[link["id"]]
            url = f"http://127.0.0.1:8600/api/papers/{ref['doc_id']}/pages/{ref['pdf_page']}.png"
            examples.append(f"- {key}　{detail} [PDF 第 {ref['pdf_page']} 页]({url})")
    for row in rows:
        reason=next((v["reason"] for v in row["new_votes"] if v["verdict"]==row["new"]),"评阅意见不一致")
        lines.append(f"|[{row['id']}](citations/{row['id']}.json)|{row['historical']}|{row['old']}|{row['new']}|{row['added']}|{reason.replace('|','／')}|")
    lines+=["","## 两道原页复查","",*examples]
    lines+=["","重复评同一份旧证据可能产生不同结论。本组是已用于诊断的回归样本，不能据此推算整套题库的正确率。正文逐字固定，沿用其先前的技术评阅。"]
    (OUT/"38轮引用补证对照.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print(totals, flush=True)


if __name__ == "__main__":
    main()

