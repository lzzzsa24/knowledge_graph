"""Replay frozen answers through the live citation reader without generating new answers."""
import argparse
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import anchored_answer_first as baseline
from answer_first import BASE, CATALOG, PILOT, ROOT, inputs, paired, page_sources, read, restore, save, sha
from kg_pilot import codex_subscription
from web import anchored_citations, citation_review

OLD=baseline.OUT
PAGE_REVIEW=OLD.with_name(OLD.name+"_page_review")
TARGETED=PAGE_REVIEW.with_name(PAGE_REVIEW.name+"_targeted")
OUT=PAGE_REVIEW


def call(messages,name):
    start=time.perf_counter()
    raw,usage,_=codex_subscription.run_subscription(messages,OUT/"calls"/(name+"-"+uuid4().hex[:8]),
        OUT/"media",model="gpt-6.2-sol",effort="high",supports_websockets=False)
    return raw,usage,round(time.perf_counter()-start,3)


def audit_turn(q,i,documents):
    name=f"{q['id']}.{i}"
    file=name+".json"
    dest=OUT/"citations"/file
    row=read(BASE/"answers/native"/file)
    a=read(OLD/"answers"/file)
    digest=hashlib.sha256(a["answer"].encode()).hexdigest()
    if digest!=read(OLD/"citations"/file)["body_sha256"] or a["source_trace_sha256"]!=sha(BASE/"answers/native"/file):
        raise ValueError("Frozen answer or evidence changed")
    if dest.exists():
        if read(dest)["body_sha256"]!=digest:raise ValueError("stale citation checkpoint")
        return
    messages=restore(next(c["messages"] for c in row["trace"]["calls"] if c["stage"]=="answer"))
    ev=messages[-1]["content"]
    pages=page_sources(row,ev if isinstance(ev,str) else ev[0]["text"])
    stats=[]
    def complete(messages,stage):
        stamp=hashlib.sha256(json.dumps(messages,ensure_ascii=False).encode()).hexdigest()
        cache=OUT/"responses"/f"{name}.{stage}.{stamp}.json"
        if not cache.exists():
            raw,usage,secs=call(messages,name+"-"+stage)
            parsed=json.loads(raw.strip().removeprefix(chr(96)*3+"json").removeprefix(chr(96)*3).removesuffix(chr(96)*3))
            if not isinstance(parsed,dict) or not isinstance(parsed.get("links"),list):
                raise ValueError("Invalid audit response")
            save(cache,dict(raw=raw,usage=usage,seconds=secs))
        record=read(cache)
        stats.append(dict(stage=stage,seconds=record["seconds"]))
        return record["raw"]
    permitted = anchored_citations.expansion_scope(a["prompt"], documents)
    started=time.perf_counter()
    result=citation_review.review(PILOT,a["prompt"],a["answer"],a["claims"],pages,ev,permitted,CATALOG,complete)
    if result["warnings"]:
        raise RuntimeError(result["warnings"][0])
    used={l["id"] for l in result["links"]}
    refs=[{k:p[k] for k in ("id","doc_id","title","pdf_page","pdf_sha256","visual") if k in p}
          for sid,p in pages.items() if sid in used]
    save(dest,dict(body_sha256=digest,sources=refs,stats=stats,review_seconds=round(time.perf_counter()-started,3),**result))
    print(name,len(result["links"]),"links,",result["added"],"extra pages",flush=True)


def main():
    global OUT
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers",type=int,default=2,choices=(1,2,3,4))
    parser.add_argument("--targeted",action="store_true",help="Compare targeted retrieval with the archived full-page review")
    args=parser.parse_args()
    if args.targeted:
        OUT=TARGETED
    qs,m,lock=inputs()
    OUT.mkdir(exist_ok=True)
    lock.update(phase="fixed answers, new page verification",baseline_results=sha((PAGE_REVIEW if args.targeted else OLD)/"comparison.json"),
        code={f:sha(ROOT/f) for f in ("web/citation_review.py","web/citation_search.py","src/kg_pilot/page_quotes.py")})
    paired.write_once(OUT/"run_lock.json",lock)
    def work(item):
        for attempt in range(3):
            try:
                return audit_turn(*item,m["documents"])
            except (OSError,ValueError,RuntimeError) as exc:
                print("attempt",attempt+1,item[0]["id"],str(exc)[:350],flush=True)
                if attempt==2:raise
                time.sleep(10*(attempt+1))
    with paired.process_lock(OUT),ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(work,[(q,i) for q in qs for i in range(1,len(q["turns"])+1)]))


if __name__=="__main__":
    main()

