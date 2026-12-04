"""Retest the changed native page/citation path using original prompts, scopes and checkpoints."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
import sys
import tempfile
import time

from build_question_catalog import ROOT, PILOT, PRIVATE, PUB, BENCH, OUT, FULL, OPEN, read

sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(PRIVATE / "hb_216_20261201")]
import run
from kg_pilot import codex_subscription
from kg_pilot.native_query import QUERY_ENGINE
from prepare import sha, write_once

DEST = PRIVATE / "catalog_page_retest_20261201"
SMALL = BENCH / "rag_formal_evaluation/small_20261122"
EARLY = SMALL.parent / "native_20261122"
SNAP = ROOT / ".cache/native-question-replay-20261122"
RUNS = (FULL, OPEN+"-page-retest", "architecture60-mix-repeat")


def request_digest(stage, messages):
    dump=json.dumps([run.MODEL,"high",stage,messages],sort_keys=True,ensure_ascii=False,separators=(",",":"))
    return sha256(dump.encode("utf8")).hexdigest()


def archived_planning(cases):
    planning={}
    for case in cases:
        if case["baseline"] not in (FULL,OPEN+"-page-retest"):
            continue
        base="hb_216_20261201" if case["baseline"]==FULL else "professional_v1_20261201"
        lock=read(PRIVATE/base/"run_lock.json")
        if (lock.get("model"),lock.get("effort"),lock.get("channel")) != (run.MODEL,"high","subscription"):
            continue
        for n in range(1,len(case["turns"])+1):
            f=PRIVATE/base/"results/native"/f"{case['id']}.{n}.json"
            if not f.is_file():
                continue
            for call in read(f).get("trace",{}).get("calls",[]):
                if call["stage"] in ("keywords","comparison_plan") and call.get("raw") and call.get("messages"):
                    key=request_digest(call["stage"],call["messages"])
                    planning[key]=(call["raw"],str(f.relative_to(ROOT)))
    return planning


def checkpoint_calls(planning):
    complete=run.native._completion
    def call(status,connection,key,messages,stage,trace):
        assert status["model"]==run.MODEL and status["effort"]=="high"
        digest=request_digest(stage,messages)
        cache=DEST/"stages"/(digest+".json")
        if cache.exists():
            record=read(cache)
            origin="本次请求检查点"
        elif digest in planning:
            raw,origin=planning[digest]
            record=dict(raw=raw)
        else:
            raw=complete(status,connection,key,messages,stage,trace)
            run.save(cache,dict(raw=raw,stage=stage))
            return raw
        trace["calls"].append(dict(stage=stage,messages=messages,usage={},raw=record["raw"],reused=origin))
        return record["raw"]
    run.native._completion=call


def select():
    catalog = read(OUT)["questions"]
    bank = {r["id"]:r for r in catalog}
    selected, controls = [], {}

    def inspect(qid, baseline, turns, scope):
        reasons = set()
        for t in turns:
            a = t["answer"]
            if a["status"] != "answered":
                reasons.add("原路线未完成")
                continue
            seen = {(p["doc_id"], p["pdf_page"]) for p in (a.get("diagnostics") or {}).get("candidate_pages", [])}
            expected = {(p["doc_id"],p["pdf_page"]) for p in t["refs"]}
            review = a.get("review") or {}
            if not seen:
                reasons.add("未定位原页")
            if review.get("citation_support") == "insufficient":
                reasons.add("引用支撑不足")
            if review.get("content") != "complete":
                if not a.get("citations"):
                    reasons.add("未答全且无可用引用")
                if expected and not expected & seen:
                    reasons.add("未答全且未命中参考页")
                if len({d for d,_ in expected}) > 1 and {d for d,_ in expected} - {d for d,_ in seen}:
                    reasons.add("未答全且缺少比较文献")
        case = dict(id=qid, baseline=baseline, scope=scope, reasons=sorted(reasons), turns=bank[qid]["turns"])
        if reasons:
            selected.append(case)
        elif all(t["answer"].get("review",{}).get("content")=="complete" for t in turns):
            controls.setdefault(bank[qid]["ability"],[]).append(case)

    for rid in RUNS:
        arc = read(PUB / (rid+".json"))
        for q in arc["questions"]:
            inspect(q["id"],rid,[dict(answer=t.get("retries",{}).get("native",t["answers"]["native"]),
                    refs=t.get("references",[])) for t in [q,*q.get("followups",[])]],arc["info"]["corpus_documents"])
    earlier = {x["id"]:x for x in read(EARLY/"judgments.json")}
    for q in read(SMALL/"review.json")["cases"]:
        qid = q["id"]
        old = read(EARLY/"sol_high"/(qid+".json"))
        trace = read(EARLY/"answers"/(qid+".json"))["trace"]
        grade, supported = earlier[qid]["sol_high"]
        answer = dict(status="answered" if old.get("result",{}).get("answer") else "error",
                      citations=old.get("result",{}).get("sources",[]),review=dict(
                      content="complete" if grade=="pass" else "partial" if grade=="partial" else "failed",
                      citation_support="supported" if supported else "insufficient"),
                      diagnostics=dict(candidate_pages=[dict(doc_id=d,pdf_page=n) for _,d,n in trace.get("pages",[])]))
        inspect(qid,"sol-high-dev10",[dict(answer=answer,refs=[dict(doc_id=d,pdf_page=n) for d,n in q["pages"]])],93)
    for group in controls.values():
        q = min(group,key=lambda v:sha256(v["id"].encode()).digest())
        selected.append(dict(q,reasons=["原本答全的回归对照"]))
    return sorted(selected,key=lambda v:(v["scope"],v["id"]))


def run_case(case, scope, index, frozen):
    history = []
    for n, prompt in enumerate(case["turns"],1):
        name = f"{case['id']}.{n}.json"
        path = DEST/"answers"/name
        if path.is_file():
            record = read(path)
            if record["prompt"] != prompt:
                raise RuntimeError("checkpoint prompt changed")
        else:
            start = time.monotonic()
            assert sha(index/"framework/native_library/manifest.json") == frozen
            trace = {"calls":[]}
            result = run.native.answer(PILOT,prompt,history,channel="subscription",model=run.MODEL,
                                       allowed_docs=scope,index_pilot=index,trace=trace)
            assert result["retrieval"]["engine"]==QUERY_ENGINE
            assert all(s["doc_id"] in scope for s in trace.get("hits",[]) + result["sources"])
            for call in trace["calls"]:
                call["messages"] = run.archive_messages(call["messages"])
            record = dict(id=case["id"],turn=n,prompt=prompt,status="answered",result=result,trace=trace,
                          transport="subscription-cli-websocket-disabled",
                          seconds=round(time.monotonic()-start,2),baseline=case["baseline"],scope=len(scope))
            run.save(path,record)
            print("answered",name,record["seconds"],flush=True)
        history.extend([dict(role="user",content=prompt),dict(role="assistant",content=record["result"]["answer"])])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope",type=int,choices=(93,216))
    parser.add_argument("--workers",type=int,choices=(1,2),default=2)
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--freeze-planning",action="store_true",
                        help="Reuse original keyword or comparison planning only for byte-identical model inputs.")
    args=parser.parse_args()
    cases = select()
    DEST.mkdir(exist_ok=True,parents=True)
    scopes = {216:read(PRIVATE/"hb_216_20261201/scope.json"),93:read(SMALL/"scope.json")["documents"]}
    indexes = {216:PILOT,93:SNAP}
    stamps = {}
    for size,index in indexes.items():
        path = index / "framework/native_library/manifest.json"
        m = read(path)
        assert len(scopes[size])==size and all(m["documents"][d]["sha256"]==row["sha256"] for d,row in scopes[size].items())
        stamps[size]=sha(path)
    status=run.qa.generation_settings("subscription",run.MODEL)[0]
    assert status["model"]==run.MODEL and status["effort"]=="high"
    write_once(DEST/"selection.json",cases)
    write_once(DEST/"lock.json",dict(manifests={str(k):v for k,v in stamps.items()},model=run.MODEL,effort="high",
                                    code={k:sha(ROOT/k) for k in ["web/native.py","src/kg_pilot/native_query.py",
                                                                 "src/kg_pilot/native_query_index.py"]}))
    print(len(cases),"questions",sum(len(q["turns"]) for q in cases),"turns",flush=True)
    if args.check:
        return
    temp=ROOT/".cache/catalog-retest-temp"
    temp.mkdir(exist_ok=True,parents=True)
    os.environ.update(TMP=str(temp),TEMP=str(temp),TOKENIZERS_PARALLELISM="false")
    tempfile.tempdir=str(temp)
    run.OUT=DEST
    run.install_trace()
    checkpoint_calls(archived_planning(cases) if args.freeze_planning else {})
    subscribe=codex_subscription.run_subscription
    def timed_subscription(*args,**kwargs):
        start=time.monotonic()
        try:
            return subscribe(*args,**kwargs,supports_websockets=False)
        except (RuntimeError,OSError) as exc:
            run.save(DEST/"attempts"/f"service.{time.time_ns()}.json",
                     dict(error=str(exc)[:700],seconds=round(time.monotonic()-start,1)))
            raise
    codex_subscription.run_subscription=timed_subscription
    for size in ([args.scope] if args.scope else (93,216)):
        pending=[q for q in cases if q["scope"]==size and
                 not all((DEST/"answers"/f"{q['id']}.{i+1}.json").is_file() for i in range(len(q["turns"])))]
        workers=args.workers
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for pos in range(0,len(pending),workers):
                batch=pending[pos:pos+workers]
                jobs=[pool.submit(run_case,q,scopes[size],indexes[size],stamps[size]) for q in batch]
                failed=[]
                for q,job in zip(batch,jobs):
                    try:
                        job.result()
                    except run.qa.QAError as exc:
                        run.save(DEST/"attempts"/f"{q['id']}.{time.time_ns()}.json",dict(id=q["id"],error=str(exc)))
                        if "CLI" not in str(exc):
                            raise
                        failed.append(q)
                        print("retry",q["id"],type(exc).__name__,flush=True)
                if failed:
                    time.sleep(30)
                for q in failed:
                    run_case(q,scopes[size],indexes[size],stamps[size])


if __name__=="__main__":
    main()
