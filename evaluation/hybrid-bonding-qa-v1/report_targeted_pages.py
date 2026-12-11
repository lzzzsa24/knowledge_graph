"""Compare original physical-page targets, fixed-answer evidence and post-answer verification time."""
from collections import Counter
from hashlib import sha256
from unittest.mock import patch

from citation_replay import BASE, CATALOG, PILOT, OLD, PAGE_REVIEW, TARGETED, inputs, read, save
from web import anchored_citations, citation_search, citation_review
from report_citation_replay import consensus


CAUSES = {
    "PRO-010.2": "检索器已收到 EMC/PID 与 PI/PI 的比较请求。原论文第 5 页排在该请求第 10，只取前两页，已选的 6 页都未覆盖这项比较。",
    "PRO-016.1": "核验器接受了菊花链导通及材料低互连电阻的文字，未再为单接点电阻测量提出请求。检索器没有收到这项任务。",
    "PRO-020.1": "模型识别出单分子层污染缺证，却把这项一般机制限定到 S2 的论文。六个请求各自的同篇候选都为空，直接讨论该尺度的另一篇综述未受检索。",
    "PRO-025.2": "模型提出了 20 µm 节距的焊料补偿问题。全库用整段英文词组匹配，命中了泛化的量产表述，目标研究第 5 页未进入排序。",
    "PRO-034.1": "找裂纹检测实例的两个请求均限定到 S2，只检索了其中讨论 SAM 的论文。另外两个请求在另一篇里找 X 射线和太赫兹，未搜索有红外显微测量实例的研究。",
    "PRO-050.1": "模型发起了分辨率、吞吐量和微空洞等检索。已定位的目标页在一个相关请求排第 3，被每个请求只取前两页的限制截断。",
    "HBX-17.1": "论文选对了。两个请求使用较长完整短语，缩写、连字符和用词差异使原文方法页都没有匹配到，新增候选为零。"
}


# Clause numbers identify the original diagnosed gap, for reporting only.
GAP_CLAIMS = {
    "HB26-X005.1":{2}, "PRO-010.2":{21}, "PRO-016.1":{4}, "PRO-020.1":{6},
    "PRO-025.2":{5}, "PRO-034.1":{2}, "PRO-041.1":{8,10},
    "PRO-050.1":{1,13,14,16}, "HBX-17.1":{6}, "HBX-22.1":{5,6,7,8},
}


def ranks_from_saved_requests(key, answer, trace, wanted, documents):
    initial = read(BASE/"answers/native"/(key+".json"))["trace"]["pages"]
    sources = {sid:dict(doc_id=doc,pdf_page=n) for sid,doc,n in initial}
    scope = anchored_citations.expansion_scope(answer["prompt"],documents)
    decisions = []
    rank = citation_search.rank_pages
    def inspect(gap, candidates, titles, idf):
        ranking = rank(gap,candidates,titles,idf)
        observed = {pair:index for index,(_,pair) in enumerate(ranking,1) if pair in wanted}
        decisions.append(dict(n=gap["n"],gap=gap.get("gap"),scope=gap.get("scope"),
                              source=gap.get("source"),terms=gap["terms"],candidate_count=len(candidates),
                              target_ranks=[dict(doc_id=k[0],page=k[1],rank=v) for k,v in observed.items()]))
        return ranking
    with patch.object(citation_search,"rank_pages",inspect):
        offered = citation_search.select_pages(PILOT,trace["needs"],sources,scope,
                    lambda doc:citation_review.open_original(PILOT,doc,CATALOG,documents))
    assert offered == list(map(tuple,trace["selected"]))
    return decisions


def collect():
    questions, manifest, _ = inputs()
    previous = {row["id"]:row for row in read(PAGE_REVIEW/"comparison.json")["rows"]}
    baseline = {r["id"]:r for r in read(TARGETED/"baseline_target_trace.json")}
    counts, transitions, historical = Counter(),Counter(),Counter()
    turns,targets = [],[]
    for q in questions:
        qid=q["id"]
        votes=[read(path)["votes"] for n in (1,2,3)
               if (path:=TARGETED/"grades/support"/f"{qid}.{n}.json").is_file()]
        assert len(votes)>=2
        if any([t["verdict"] for t in votes[0][lane]]!=[t["verdict"] for t in votes[1][lane]] for lane in ("old","new")):
            assert len(votes)==3
        for i in range(1,len(q["turns"])+1):
            key=f"{qid}.{i}"
            filename=key+".json"
            a=read(OLD/"answers"/filename)
            old,new=[read(root/"citations"/filename) for root in (PAGE_REVIEW,TARGETED)]
            assert old["body_sha256"] == new["body_sha256"] == sha256(a["answer"].encode()).hexdigest()
            assert not new["warnings"]
            row=dict(id=key, prompt=q["turns"][i-1], previously_published=previous[key]["new"])
            for lane in ("old","new"):
                opinions=[v[lane][i-1] for v in votes]
                row[lane]=consensus(opinions)
                row[lane+"_votes"]=opinions
                counts[lane+"_"+row[lane]]+=1
            transitions[row["old"]+"→"+row["new"]]+=1
            historical[row["previously_published"]+"→"+row["new"]]+=1
            raw_trace=read(BASE/"answers/native"/filename)["trace"]
            first_pages={(d,n) for _,d,n in raw_trace["pages"]}
            for lane,record in (("old",old),("new",new)):
                sec=sum(m["seconds"] for m in record["stats"])
                row[lane+"_seconds"]=round(sec,3)
                counts[lane+"_model_seconds"]+=sec
                counts[lane+"_model_calls"]+=len(record["stats"])
                counts[lane+"_added"]+=record["added"]
                counts[lane+"_extra_pages_cited"]+=len({(s["doc_id"],s["pdf_page"]) for s in record["sources"]}-first_pages)
                counts[lane+"_turns_search"]+=bool(record["added"])
            counts["new_wall_seconds"]+=new["review_seconds"]
            if key in baseline:
                prior=baseline[key]
                wanted=set(map(tuple,prior["targets"]))
                offered=set(map(tuple,new["search_trace"]["offered"]))
                by_id={p["id"]:(p["doc_id"],p["pdf_page"]) for p in new["sources"]}
                links=[dict(n=l["n"], doc=by_id[l["id"]][0], page=by_id[l["id"]][1], claim=a["answer"][l["start"]:l["end"]],
                            quote=l.get("quote"),region=l.get("region"),cell=l.get("cell_record"),supplement=l.get("supplement"))
                       for l in new["links"] if by_id[l["id"]] in wanted]
                before=bool(prior["cited"])
                target=dict(id=key,title=prior["title"],targets=prior["targets"],prior_cited=before,
                    prior_fetched=bool(wanted & set(map(tuple,prior["selected"]))),fetched=sorted(wanted & offered),
                    cited=sorted(wanted & set(by_id.values())),links=links,
                    initial_problem=CAUSES.get(key),current_needs=new["search_trace"]["needs"],
                    offered_pages=new["search_trace"]["offered"])
                target["query_ranks"]=ranks_from_saved_requests(key,a,new["search_trace"],wanted,manifest["documents"])
                old_refs={s["id"] for s in old["sources"] if (s["doc_id"],s["pdf_page"]) in wanted}
                for lane, matched in (("old",[l for l in old["links"] if l["id"] in old_refs]),("new",links)):
                    target[lane+"_linked_to_gap"]=any(l["n"] in GAP_CLAIMS[key] for l in matched)
                    counts[lane+"_linked_to_gap"]+=target[lane+"_linked_to_gap"]
                targets.append(target)
                assert bool(links)==bool(target["cited"])
                for metric in ("prior_cited","prior_fetched","fetched","cited"):
                    counts["target_"+metric]+=bool(target[metric])
                counts["newly_hit"]+=not before and bool(links)
                counts["retained_hit"]+=before and bool(links)
            turns.append(row)
    assert len(turns)==38 and len(targets)==10 and len(CAUSES)==7
    return dict(totals=counts,transitions=transitions,historical_transitions=historical,targets=targets,turns=turns)


def report():
    result=collect()
    save(TARGETED/"comparison.json",result)
    c=result["totals"]
    old_mean=c["old_model_seconds"]/38
    new_mean=c["new_model_seconds"]/38
    lines=["# 定向补页检索复测","","同一批 216 篇文献与第 124 代索引，30 题共 38 轮。固定上一轮答案正文、首轮检索材料及图表。新方案实际重跑核验，再用 GPT-6.2 Sol High 匿名对照上轮已存证据和本轮证据。每题投两次，有分歧的题再投一次，以多数意见评每轮。补充事实单独展示，沿用原评分口径。",
        "","|指标|上轮已公布／已记录|本次同场重评上轮|改进后|","|---|---:|---:|---:|",
        f"|10 轮中至少引用一张预先定位目标页|{c['target_prior_cited']}/10|—|{c['target_cited']}/10|",
        f"|10 轮中至少取回一张目标页|{c['target_prior_fetched']}/10|—|{c['target_fetched']}/10|",
        f"|目标页至少关联原缺口所在陈述|{c['old_linked_to_gap']}/10|—|{c['new_linked_to_gap']}/10|",
        f"|全部核心事实获原页支持|25/38|{c['old_all']}/38|{c['new_all']}/38|",
        f"|核验模型调用时长总和 ÷ 38（秒/轮）|{old_mean:.1f}|—|{new_mean:.1f}|",
        f"|核验模型调用次数|{c['old_model_calls']}|—|{c['new_model_calls']}|",
        "",f"新方案从开始核验到结束的实际平均耗时为 {c['new_wall_seconds']/38:.1f} 秒/轮，含本地搜索和读 PDF。旧版未记录这段完整墙钟时间。可比的模型耗时保留服务等待，排除出答案前的检索、正文、评分和失败重试。每轮运行时间各自计入总和，同时处理的轮次也各自计时。",
        "",f"同场盲评逐轮变动为 {dict(result['transitions'])}。旧版 {c['old_turns_search']} 轮共新增 {c['old_added']} 候选页，新版 {c['new_turns_search']} 轮共新增 {c['new_added']} 页。旧版与新版分别有 {c['old_extra_pages_cited']} 页和 {c['new_extra_pages_cited']} 页实际形成引用，同一物理页跨轮分别计数。","",
        "上一轮曾给旧方案 25 轮全部支持，本次把相同的旧答卷和旧引用与新版一起盲评，给出 18 轮。复核两次提交给评阅器的旧版材料，37 轮的正文、引用和图片完全一致。另 1 轮 PRO-050.1 多展示了一张已引原页的整页图，两次均评为全部支持。7 轮降级均发生在旧版材料相同的轮次。并排比较对象不同，自动评阅存在可观波动。",
        "","## 七轮旧版漏失的原因",""]
    for t in result["targets"]:
        if t["initial_problem"]:
            lines.append("- **"+t["id"]+"**　"+t["initial_problem"])
    lines+=["","## 10 轮的目标页","","目标页在改动前已从原 PDF 定位。沿用上一轮定义，每轮实际引用至少一张目标页即计一次。表中同时列出取回与引用。资料库可有其他能够直接支持结论的页面。",
            "","|题号|预先定位的直接原页|上轮引用|本轮取回|本轮引用|关联原缺口陈述|","|---|---|---|---|---|---|"]
    for t in result["targets"]:
        pages="、".join(f"[{d} 第 {n} 页](http://127.0.0.1:8600/api/papers/{d}/pages/{n}.png)" for d,n in t["targets"])
        lines.append(f"|{t['id']}|{pages}|{'是' if t['prior_cited'] else '否'}|{'是' if t['fetched'] else '否'}|{'是' if t['cited'] else '否'}|{'是' if t['new_linked_to_gap'] else '否'}|")
    remaining=[t for t in result["targets"] if not t["fetched"]]
    if remaining:
        lines+=["","## 仍未入选的目标页","","名次取原缺口对应检索请求中该目标页的最高位置。系统每个缺口合并多条请求，优先给不同结论分配页位，每轮最多 8 页。",""]
        for t in remaining:
            ranks=[r["rank"] for q in t["query_ranks"] if q["n"] in GAP_CLAIMS[t["id"]] for r in q["target_ranks"]]
            status=f"最高排第 {min(ranks)}" if ranks else "未进入原缺口检索请求的排序"
            lines.append(f"- {t['id']}　{status}。")
    gao=next(t for t in result["targets"] if t["id"]=="PRO-025.2")
    if gao["cited"] and not gao["new_linked_to_gap"]:
        lines+=["","Gao 案例的第 5 页已取回，也用于解释一般互连机制。对应 20 µm 节距的两条候选短引仍被拒。复核 PDF 字体段发现，部分微米符号保存为 SymbolMT 的私用字符 U+F06D。仅在该字体段把它还原成 µ，两条短引均能在原页连续匹配。该诊断未计入本轮核验成绩。"]
    lines+=["","## 查到的目标页怎样用于作答",""]
    for t in result["targets"]:
        if not t["links"]:
            continue
        lines+=["### "+t["id"],""]
        seen=set()
        for link in t["links"]:
            fact=link["supplement"] or link["claim"]
            witness=link["quote"] or (link["region"] or {}).get("readout") or str(link["cell"] or "")
            if not witness or (fact,witness) in seen:
                continue
            seen.add((fact,witness))
            url=f"http://127.0.0.1:8600/api/papers/{link['doc']}/pages/{link['page']}.png"
            lines.append(f"- {fact}　[{witness[:170]}]({url})")
        lines.append("")
    lines+=["","## 38 轮逐项结果","","|题号|上次公布|本次重评旧版|新版|旧/新核验秒数|新版评阅依据举例|","|---|---|---|---|---:|---|"]
    for x in result["turns"]:
        reason=next((v["reason"] for v in x["new_votes"] if v["verdict"]==x["new"]),"评阅意见不一致")
        lines.append(f"|[{x['id']}](citations/{x['id']}.json)|{x['previously_published']}|{x['old']}|{x['new']}|{x['old_seconds']:.1f} / {x['new_seconds']:.1f}|{reason.replace('|','／')}|")
    lines+=["","[查看各目标页实际关联的结论、短引、图表区域与两版逐轮投票](comparison.json) · [查看旧版逐请求检索范围、目标排名及最终选页](baseline_target_trace.json)"]
    (TARGETED/"补页检索38轮复测.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print(c,result["transitions"],flush=True)


if __name__=="__main__":
    report()

