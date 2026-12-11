"""V1.0 release evaluation. Use the product answer-first entry point and freeze both banks."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Event
import argparse
import re
import time
import uuid

from run_standard_benchmark import ROOT, PILOT, OLD_SUITE, STEMS, RUBRICS, LANES, load_inputs, paired, read, sha

BASE = PILOT / "evaluation/private/hb_v1_20261206"
BANK = OLD_SUITE / "bank.json"
PILOT_IDS = {
    "standard": "A1 A4 B3 B18 C3 C11 D3 D10".split(),
    "professional": "HB26-F005 PRO-018 HBX-21 HB26-X005 FULL-02 PRO-049 HB26-H005 HB26-H040".split(),
}
engine = paired.product_run
save = engine.save


def banks():
    questions, _ = load_inputs()
    professional = read(BANK)
    suites = {"standard":[dict(id=q["id"], group=q["类别"], turns=[q["题面"]]) for q in questions],
              "professional":[dict(id=q["id"], group=q["section"], turns=q["turns"]) for q in professional["questions"]]}
    for key,items in suites.items():
        assert len({q["id"] for q in items})==len(items)
        assert set(PILOT_IDS[key]) <= {q["id"] for q in items}
    assert [sum(len(q["turns"]) for q in v) for v in suites.values()]==[256,265]
    return suites


def freeze():
    scope, lock = paired.inputs(read(BANK))
    for path in [STEMS,RUBRICS,Path(__file__).resolve(),*(ROOT/"web"/name for name in
            ["answer_depth.py","study_evidence.py","anchored_citations.py","citation_search.py","citation_review.py",
             "deferred_citations.py"])]:
        lock["files"][str(path.relative_to(ROOT))]=sha(path)
    lock.update(pilot_ids=PILOT_IDS, standard="pilot-256-v0.96", answer_first=True,history="web-source-titles")
    initial=BASE/"initial/run_lock.json"
    if initial.exists():
        prior=read(initial)
        for file,digest in prior["files"].items():
            if file!=str(Path(__file__).resolve().relative_to(ROOT)) and lock["files"][file]!=digest:
                raise ValueError(f"单轮题复用要求同版输入 {file}")
        lock["single_turn_reuse"]=sha(initial)
    paired.write_once(BASE/"run_lock.json",lock)
    return scope,lock


def web_history(result):
    """Mirror app.js chatHistory, including titles and evidence added after the first answer."""
    sources={p["id"]:p for p in result.get("sources",[])}
    issues={p["id"]:p for p in [*sources.values(),*result.get("citation_issues",[])] if p.get("quote_issue")}
    def annotate(match):
        sid=match[1]
        p=issues.get(sid,{})
        spans=p.get("quote_checks",[])
        status={"candidate_only":"候选原页 · 引文未核验",
                "partial_quote":f"{sum(bool(s.get('matched')) for s in spans)}/{len(spans)} 段已核验"}.get(
                    p.get("quote_issue"),"引文未核验")
        title=sources.get(sid,{}).get("title","")
        return match[0]+(f"（{status}）" if p else "")+(f"（当轮来源《{title[:240]}》）" if title.strip() else "")
    body=result.get("original_answer")
    if body:
        titles=dict.fromkeys(p["title"][:240] for sid,p in sources.items()
                             if p.get("title") and f"[{sid}]" in result["answer"])
        if titles:
            body+="\n当轮引用文献："+"、".join(f"《{title}》" for title in titles)
    else:
        body=re.sub(r"\[(S\d+)\]",annotate,result["answer"])
    notes=dict.fromkeys(p["supplement"] for p in result.get("citation_links",[]) if p.get("supplement"))
    return body+("\n原页补证："+"\n".join(notes) if notes else "")


def answer(suite,lane,item,scope,lock,stop):
    folder=BASE/suite/"answers"
    history=[]
    for turn,prompt in enumerate(item["turns"],1):
        path=folder/lane/f"{item['id']}.{turn}.json"
        if path.is_file():
            record=read(path)
            if (record["prompt"],record["lane"],record["turn"],record["status"])!=(prompt,lane,turn,"answered"):
                raise ValueError(f"Checkpoint mismatch {path}")
        else:
            for attempt in range(3):
                if stop.is_set() or (BASE/"pause").exists():
                    return
                if sha(engine.MANIFEST)!=lock["manifest_sha256"]:
                    raise RuntimeError("文献版本发生变化")
                start=time.monotonic()
                trace={"calls":[]}
                record=dict(id=item["id"],turn=turn,lane=lane,group=item["group"],prompt=prompt,started=engine.now())
                def preview(body):
                    record["visible_seconds"]=round(time.monotonic()-start,2)
                    record["first_answer"]=body["answer"]
                try:
                    if lane=="demo":
                        engine.STATE.demo=trace["calls"]
                        result=engine.qa.answer_question(prompt,history,channel="subscription",model=engine.MODEL,
                                                          parallel=True,suggest_title=turn==1)
                        if any("语义检索暂时不可用" in w for w in result["warnings"]):
                            raise RuntimeError("Dense retrieval offline")
                    else:
                        result=engine.native.answer(PILOT,prompt,history,channel="subscription",model=engine.MODEL,
                            trace=trace,allowed_docs=scope,on_body=preview,suggest_title=turn==1)
                        if result["retrieval"]["generation"]!=lock["generation"] or "first_answer" not in record:
                            raise RuntimeError("原生问答版本或先答后核验入口异常")
                        for call in trace["calls"]:
                            call["messages"]=engine.archive_messages(call["messages"])
                    if not result["answer"].strip():
                        raise ValueError("Missing body")
                    for ref in result.get("sources",[]):
                        if not 1<=ref["pdf_page"]<=scope[ref["doc_id"]]["pages"]:
                            raise ValueError("引用页码越界")
                    elapsed=round(time.monotonic()-start,2)
                    record.setdefault("visible_seconds",elapsed)
                    record.update(result=result,trace=trace,seconds=elapsed,finished=engine.now(),status="answered")
                    save(path,record)
                    print(suite,lane,item["id"],turn,elapsed,flush=True)
                    break
                except Exception as exc:
                    diag=f"{type(exc).__name__}: {exc}"[:550]
                    save(folder/"attempts"/lane/f"{path.name}.{uuid.uuid4().hex}.json",
                         dict(id=item["id"],turn=turn,error=diag))
                    print(lane,item["id"],diag,flush=True)
                    if "usage limit" in diag.lower() or "额度已用" in diag:
                        stop.set()
                        raise
                    if attempt==2:
                        raise
                    time.sleep(8*(attempt+1))
                finally:
                    engine.STATE.demo=None
        if turn<len(item["turns"]):
            history.extend([dict(role="user",content=prompt),dict(role="assistant",content=web_history(record["result"]))])


def run(workers):
    scope,lock=freeze()
    paired.configure_runtime(BASE)
    suites=banks()
    stop=Event()
    for phase in ("pilot","standard","professional"):
        jobs=[]
        for name, items in suites.items():
            if phase not in ("pilot",name):
                continue
            for item in items:
                if phase=="pilot" and item["id"] not in PILOT_IDS[name]:
                    continue
                jobs.extend((name,lane,item) for lane in LANES)
        print(phase,len(jobs),"question-route pairs",flush=True)
        # Media is content-addressed and shared across both suites.
        with ThreadPoolExecutor(max_workers=workers) as pool:
            tasks=[pool.submit(answer,*job,scope,lock,stop) for job in jobs]
            failures=[]
            for task in as_completed(tasks):
                if task.exception():
                    failures.append(str(task.exception())[:250])
                    if phase=="pilot" or len(failures)>=4:
                        stop.set()
        if failures:
            raise RuntimeError(f"Failed {len(failures)}: {failures[:4]}")
        if (BASE/"pause").exists():
            return
        for name,lane,item in jobs:
            for n in range(1,len(item["turns"])+1):
                row=read(BASE/name/"answers"/lane/f"{item['id']}.{n}.json")
                assert row["status"]=="answered" and row["trace"]["calls"]
        save(BASE/f"{phase}.done.json",dict(pairs=len(jobs),finished=engine.now()))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--workers",type=int,default=12,choices=range(1,21))
    BASE.mkdir(exist_ok=True,parents=True)
    with paired.process_lock(BASE):
        run(cli.parse_args().workers)

