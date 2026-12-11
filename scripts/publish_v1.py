"""Prepare the release catalog and publish only complete, hash-bound dual evaluations."""
import argparse
from collections import Counter, defaultdict
from datetime import date
import os
from pathlib import Path
from statistics import mean
from tempfile import NamedTemporaryFile

import grade_v1
from grade_v1 import (BASE, STANDARD, PROFESSIONAL, bank, rules, scope, professional,
                      rubrics, standard, read, sha, save, LANES)
from run_v1 import ROOT, PILOT, banks
import publish_standard_benchmark as pub
from scripts.publish_legacy_evaluations import publish
from web.evaluations import Archive, Question, Turn, Review, Page, Reference

LABELS={"standard":"通用能力基准","professional":"专业文献问答"}
RUNS={"standard":"hb-v1-standard-256-20261206","professional":"hb-v1-professional-238-20261206"}
OLD="hb-standard256-v096-d64-evidence-20261206"
STATIC=pub.STATIC
GOLD=read(ROOT/bank["source_files"]["hb216-20261201"]["grading_key_path"])


def original_pages(qid,n):
    gold=GOLD.get(qid,{})
    raw=gold.get("evidence",[])
    if gold.get("turns"):
        raw=[raw[i] for i in gold["turns"][n-1]["evidence"]]
    refs=[]
    for evidence in raw:
        assert evidence["sha256"]==scope[evidence["doc_id"]]["sha256"]
        refs.append(Reference(doc_id=evidence["doc_id"],pdf_page=evidence["pdf_page"],anchor=evidence["anchor"]))
    for role in gold.get("roles",[]):
        refs.extend(Reference(doc_id=role["doc_id"],pdf_page=a["pdf_page"],anchor=a["quote"])
                    for a in role.get("anchors",[]))
    exception=rules[qid]["turns"][n-1].get("evidence_rule")
    if exception:
        doc=exception["doc_id"]
        refs=[next((r for r in refs if (r.doc_id,r.pdf_page)==(doc,p)),Reference(doc_id=doc,pdf_page=p))
              for p in exception["sufficient_any_pdf_page"]]
    return refs


def reference(suite,qid,n):
    if suite=="standard":
        row=rubrics[qid]
        pieces=[row["参考答案"],"\n".join(" · ".join(p) for p in row["评分"])]
        pieces.extend(f"{r['locator']} {r['url']}" for r in row.get("来源定位",[]))
    else:
        rule=rules[qid]
        t=rule["turns"][n-1]
        pieces=[t.get("example_path",""),"必答要点\n"+"\n".join("· "+s for s in t["required"])]
        if t.get("optional"):
            pieces.append("补充说明\n"+"\n".join(t["optional"]))
        if t.get("alternative_full_credit"):
            pieces.append("也可接受\n"+"\n".join(t["alternative_full_credit"]))
        pieces.append(t.get("evidence_note",""))
        targets=rule.get("evidence_targets",{})
        if targets:
            pieces.append("跨研究取证\n"+"\n".join(targets["claims"]))
    return "\n\n".join(v for v in pieces if v)


def build_catalog():
    source={r["id"]:r for r in bank["questions"]}
    suites={}
    for name,items in banks().items():
        rows=[]
        for q in items:
            qid=q["id"]
            title=rubrics[qid]["标题"] if name=="standard" else source[qid]["subject"]
            rows.append({**q,"topic":title,"reference":[reference(name,qid,n+1) for n in range(len(q["turns"]))]})
        suites[name]=dict(name=LABELS[name],edition="pilot-256-v0.96" if name=="standard" else bank["edition"],
                          run=RUNS[name],questions=rows)
    assert sum(len(s["questions"]) for s in suites.values())==494
    save(STATIC/"release-banks.json",suites)


def grades_professional(item):
    opinions={}
    for judge,model in standard.JUDGES.items():
        folder=PROFESSIONAL/"grades"/item["id"]/judge
        packet=read(folder/"input.json")
        if (packet["model"],packet["effort"],packet["questions"],packet["rule"])!=(
                model,standard.EFFORT,item["turns"],rules[item["id"]]):
            raise ValueError(f"评阅版本不一致 {item['id']}")
        for key in packet["keys"].values():
            actual=[sha(PROFESSIONAL/"answers"/key["lane"]/f"{item['id']}.{i+1}.json") for i in range(len(item["turns"]))]
            if actual!=key["hashes"]:
                raise ValueError("专业答卷指纹变化")
        opinions[judge]=read(folder/"result.json")["grades"]
    return opinions


def assess(opinions,lane,n):
    turns={j:r[lane]["turns"][n-1] for j,r in opinions.items()}
    scores=[x["score"] for x in turns.values()]
    citation={x["citations"] for x in turns.values()}
    support="supported" if citation=={"all"} else "insufficient" if citation<={"some","none"} else None
    state="complete" if scores==[2,2] else "failed" if scores==[0,0] else "partial"
    text={"all":"支持","some":"部分支持","none":"缺少支持","unknown":"待核","na":"不适用"}
    notes=[]
    for j,t in turns.items():
        label={2:"答全",1:"部分答对",0:"未答对",None:"待判"}[t["score"]]
        notes.append(f"{j} {label}，{t['reason']} 引用{text[t['citations']]}。")
    if len(set(scores))>1 or None in scores:
        notes.insert(0,"双评有分歧或待判。")
    if None in scores or len(set(scores))!=1:
        return None,scores," ".join(notes)
    return Review(content=state,note=" ".join(notes),citation_support=support),scores,None


def build(suite):
    folder=STANDARD if suite=="standard" else PROFESSIONAL
    lock=read(BASE/"run_lock.json")
    if not (BASE/f"{suite}.done.json").exists():
        raise ValueError("答卷仍未全部生成")
    protocol=read(BASE/"judging/protocol.json")
    if protocol!=dict(models=standard.JUDGES,effort=standard.EFFORT,standard=sha(Path(standard.__file__)),
                      professional=sha(Path(professional.__file__)),script=sha(Path(grade_v1.__file__)),runner=sha(BASE/"run_lock.json")):
        raise ValueError("双评协议或脚本指纹变化")
    for source in bank["source_files"].values():
        for key in ("questions","grading_key"):
            if sha(ROOT/source[key+"_path"])!=source[key+"_sha256"]:
                raise ValueError("题库原始文件指纹变化")
    for path,digest in lock["files"].items():
        if sha(ROOT/path)!=digest:
            raise ValueError(f"冻结输入变化 {path}")
    prior=Archive.model_validate_json((PILOT/f"evaluation/published/{OLD}.json").read_bytes())
    current=read(STATIC/"release-banks.json")[suite]
    if current["run"]!=RUNS[suite] or [{k:q[k] for k in ("id","turns","group")} for q in current["questions"]]!=banks()[suite]:
        raise ValueError("网页题库与冻结题面不同")
    questions_out=[]
    metrics=defaultdict(list)
    timing=defaultdict(list)
    by_question={}
    points=pub.load_grades(folder) if suite=="standard" else {}
    pairs=Counter()
    categories=defaultdict(list)
    for q in current["questions"]:
        ident=q["id"]
        category=q["group"]
        reviews=grades_professional(q) if suite=="professional" else None
        turns=[]
        quality={lane:dict(disagree=False,wrong=False,unsupported=False,coverage=None) for lane in LANES}
        per_lane=defaultdict(list)
        for n,prompt in enumerate(q["turns"],1):
            answers={}
            for lane in LANES:
                path=folder/"answers"/lane/f"{ident}.{n}.json"
                row=read(path)
                if (row["prompt"],row["status"],row["id"],row["lane"],row["turn"])!=(prompt,"answered",ident,lane,n):
                    raise ValueError(f"缺少有效答卷 {path}")
                result,value=pub.make_answer((row,sha(path)),scope,points.get((ident,lane),{}))
                audit=row["result"].get("retrieval",{}).get("study_evidence",{})
                if result.diagnostics:
                    pages={(p.doc_id,p.pdf_page) for p in result.diagnostics.candidate_pages}
                    pages.update((d,p) for s in audit.get("studies",[]) for _,d,p in s["added"])
                    result.diagnostics.candidate_pages=[Page(doc_id=d,pdf_page=p) for d,p in sorted(pages)]
                info=quality[lane]
                if suite=="standard":
                    if not value:
                        raise ValueError(f"未完成双评 {ident} {lane}")
                    info.update(disagree=value["disagreements"]>0,score=value["score"],maximum=4)
                    metrics[lane,None].append(value)
                    metrics[lane,category].append(value)
                else:
                    result.review,scores,unresolved=assess(reviews,lane,n)
                    if unresolved:
                        result.warnings.append("技术评阅待判。"+unresolved)
                    info["disagree"] |= len(set(scores))>1 or None in scores
                    states=[r[lane]["turns"][n-1] for r in reviews.values()]
                    info["wrong"] |= all(t["critical"] or "wrong" in t["required"] for t in states)
                    per_lane[lane].append(None if unresolved else mean(scores))
                    targets=rules[ident].get("evidence_targets")
                    if targets:
                        info["coverage"]=all(all(r[lane]["evidence"]) and len(r[lane]["studies"])>=targets["minimum_independent_studies"] for r in reviews.values())
                info["unsupported"] |= (result.review is not None and result.review.citation_support=="insufficient" or
                    (suite=="professional" and any(t["citations"] in ("some","none","unknown") for t in states)) or
                    (suite=="standard" and value["citation"] in ("原页待复核","双评分歧")))
                if not row["result"]["answer"].strip():
                    raise ValueError("空正文")
                timing[lane].append((row["visible_seconds"],row["seconds"],result.diagnostics.input_tokens,
                                     result.diagnostics.output_tokens,result.diagnostics.calls_without_usage))
                answers[lane]=result
            turns.append(dict(prompt=prompt,reference_answer=q["reference"][n-1],answers=answers,
                              references=original_pages(ident,n) if reviews else []))
        if reviews:
            for lane,values in per_lane.items():
                quality[lane].update(score=mean(values) if None not in values else None,maximum=2)
        left,right=(quality[l]["score"] for l in LANES)
        if left is not None and right is not None:
            pairs["demo" if left>right else "native" if right>left else "equal"]+=1
            categories[category].append(right-left)
        by_question[ident]=quality
        language=GOLD.get(ident,{}).get("language","zh")
        questions_out.append(Question(id=ident,category=category,split="release",language=language,tags=[q["topic"]],
                             **turns[0],followups=[Turn(**t) for t in turns[1:]]))
    info=prior.info.model_copy(update=dict(id=RUNS[suite],label=f"V1.0 · {LABELS[suite]} {len(questions_out)} 题",
        suite_id="hybrid-bonding-standard" if suite=="standard" else "hb-professional-v1",suite_version=current["edition"],
        subset="全量",retest_of=OLD if suite=="standard" else None,retested_questions=[q.id for q in questions_out],
        date=date(2026,12,6)))
    if info.corpus_sha256!=sha(ROOT/bank["scope_path"]) or info.native_generation!=lock["generation"]:
        raise ValueError("文献版本不一致")
    archive=Archive(info=info,documents=prior.documents,questions=questions_out,source_collection=prior.source_collection)
    summary=dict(run_id=info.id,models=standard.JUDGES,grade_effort=standard.EFFORT,by_question=by_question,
        retrieval_scope="216 份资料 · 本库检索 · 先答后核验",routes={},timing={})
    for lane,values in timing.items():
        visible,elapsed,inputs,outputs,unreported=zip(*values)
        summary["timing"][lane]=dict(turns=len(values),visible=round(mean(visible),1),elapsed=round(mean(elapsed),1),
            tokens=round(mean(i+o for i,o in zip(inputs,outputs))) if not any(unreported) and None not in inputs+outputs else None,
            incomplete=sum(bool(x) for x in unreported),wrong=sum(q[lane]["wrong"] for q in by_question.values()),
            covered=sum(q[lane]["coverage"] is True for q in by_question.values()),
            targets=sum(q[lane]["coverage"] is not None for q in by_question.values()))
    if suite=="standard":
        summary.update(routes={l:pub.summarize(metrics[l,None],256) for l in LANES},
            by_category={k:{l:pub.summarize(metrics[l,k],len(v)) for l in LANES} for k,v in categories.items()},
            paired={"total":sum(pairs.values()),**pairs},paired_by_category={k:dict(count=len(v),delta=sum(v)) for k,v in categories.items()})
    else:
        summary["professional"]={l:dict(complete=sum(v[l]["score"]==2 for v in by_question.values()),
            unresolved=sum(v[l]["score"] is None for v in by_question.values()),
            disagreement=sum(v[l]["disagree"] for v in by_question.values())) for l in LANES}
    return archive,summary


def release(suites):
    path=PILOT/"evaluation/published/current.txt"
    previous=path.read_text(encoding="utf-8").splitlines()
    for suite in suites:
        archive,summary=build(suite)
        publish(PILOT,[archive])
        save(STATIC/f"{archive.info.id}-scores.json",summary)
        print(archive.info.id,summary["routes"],summary["timing"])
    ordered=list(dict.fromkeys([v for k,v in RUNS.items() if k in suites or v in previous]+previous))
    with NamedTemporaryFile(dir=path.parent,delete=False) as temp:
        temp.write(("\n".join(ordered)+"\n").encode())
    os.replace(temp.name,path)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("stage",choices=["catalog","standard","professional","all"])
    stage=cli.parse_args().stage
    if stage=="catalog":
        build_catalog()
    else:
        release(list(RUNS) if stage=="all" else [stage])

