"""Answer-first pilot on the 38 archived model contexts; each phase has its own checkpoint."""
import argparse
import base64
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from native_direct import BASE, HERE, PILOT, ROOT, inputs, paired, read, save, sha
from kg_pilot import codex_subscription
from web import deferred_citations as deferred
from web import native

OUT = BASE.with_name("hybrid_bonding_qa_2026-12-02.2_answer_first")
CATALOG = {p["doc_id"]:p for p in read(PILOT/"catalog/papers.json")}
SCOPE = read(ROOT / read(HERE/"bank.json")["scope_path"])
TIMING_IDS = ("PRO-001","PRO-034","HBX-01","FULL-02","HB26-H005","HB26-H065")

def call(messages, name):
    start = time.perf_counter()
    result, usage, _ = codex_subscription.run_subscription(
        messages, OUT/"calls"/(name+"-"+uuid4().hex[:8]), OUT/"media",
        model="gpt-6.2-sol", effort="high", supports_websockets=False)
    return result, usage, round(time.perf_counter()-start,3)

def restore(messages):
    restored = []
    for m in messages:
        if isinstance(m["content"],str):
            restored.append(m)
            continue
        parts = []
        for p in m["content"]:
            if p["type"] == "text":
                parts.append(dict(p))
                continue
            if p["type"] != "image" or not re.fullmatch(r"[a-f0-9]{64}", p["sha256"]):
                raise ValueError("Unexpected archived attachment")
            raw=(BASE/"answers/media"/p["sha256"]).read_bytes()
            if hashlib.sha256(raw).hexdigest()!=p["sha256"]:
                raise ValueError("Attachment digest changed")
            parts.append(dict(type="image_url",image_url=dict(url="data:"+p["mime"]+";base64,"+base64.b64encode(raw).decode())))
        restored.append(dict(role=m["role"],content=parts))
    return restored

def page_sources(row, text):
    raw=row["trace"]
    hits=[]
    for sid,doc,n in raw["pages"]:
        if doc not in SCOPE or not 1<=n<=SCOPE[doc]["pages"]:
            raise ValueError("Source out of scope")
        hits.append(dict(doc_id=doc,page=n,page_end=n,pdf=str(ROOT/CATALOG[doc]["local_path"]),
                         pdf_sha256=SCOPE[doc]["sha256"],title=SCOPE[doc]["title"]))
    pages,_=native.source_pages(PILOT,hits,with_images=False,page_limit=None,
                                visual_pages={(v["doc_id"],v["page"]) for v in raw["visuals"]})
    lookup={(p["doc_id"],p["pdf_page"]):p for p in pages}
    sources={sid:dict(lookup[doc,n],id=sid) for sid,doc,n in raw["pages"]}
    for visual in raw["visuals"]:
        sid=visual["id"]
        # Only cells actually offered in this archived table are eligible.
        chunk = re.search(r"(?:^|\n)\["+sid+r"\] [^\n]*\n((?:G\d+R\d+C\d+ [^\n]*(?:\n|$))*)",text)
        cells={}
        if chunk:
            for line in chunk[1].splitlines():
                key,value=line.split(" ",1)
                cells[key]=value
        sources[sid]=dict(lookup[visual["doc_id"],visual["page"]],id=sid,visual=visual,cells=cells)
    return sources

def attach(name, prompt, body, messages, row):
    dest=OUT/"citations"/(name+".json")
    if dest.exists():
        if read(dest)["body_sha256"]!=hashlib.sha256(body.encode()).hexdigest():
            raise ValueError("Body checkpoint changed")
        return
    evidence=messages[-1]["content"]
    text=evidence if isinstance(evidence,str) else evidence[0]["text"]
    body_hash=hashlib.sha256(body.encode()).hexdigest()
    sources=page_sources(row,text)
    link_messages=deferred.citation_messages(prompt,body,evidence)
    start=time.perf_counter()
    raw,usage,seconds=call(link_messages,name+"-links")
    links,rejected=deferred.associate(body,raw,sources)
    used={l["id"] for l in links}
    refs=[{k:p[k] for k in ("id","doc_id","title","pdf_page","pdf_sha256","visual") if k in p}
          for sid,p in sources.items() if sid in used]
    for l in links:
        if "cell" in l:
            l["cell_record"]=sources[l["id"]]["cells"][l["cell"]]
    save(dest,dict(body_sha256=body_hash,links=links,rejected=rejected,sources=refs,raw=raw,usage=usage,
                   model_seconds=seconds,seconds=round(time.perf_counter()-start,3)))
    print("citations",name,len(links),len(rejected),flush=True)

def answer_question(q, stage):
    history=[]
    for i,prompt in enumerate(q["turns"],1):
        name=f"{q['id']}.{i}"
        row=read(BASE/"answers/native"/(name+".json"))
        assert row["prompt"]==prompt
        archived=next(c["messages"] for c in row["trace"]["calls"] if c["stage"]=="answer")
        messages=restore(archived)
        bodyfile=OUT/"answers"/(name+".json")
        if stage=="timing":
            dest=OUT/"timing"/(name+".json")
            if dest.exists(): continue
            # Alternate order. Measure identical supplied evidence, repeat within a question.
            order=["inline","deferred"] if TIMING_IDS.index(q["id"])%2==0 else ["deferred","inline"]
            times={}
            for arm in order:
                supplied=messages if arm=="inline" else deferred.body_messages(messages,history)
                body,usage,secs=call(supplied,name+"-timing-"+arm)
                times[arm]=dict(seconds=secs,usage=usage,body=body)
            save(dest,dict(order=order,arms=times))
            continue
        if not bodyfile.exists():
            if stage!="answers": raise ValueError("Missing body: "+name)
            body,usage,seconds=call(deferred.body_messages(messages,history),name+"-body")
            save(bodyfile,dict(id=q["id"],turn=i,prompt=prompt,answer=body,usage=usage,seconds=seconds,
                               body_sha256=hashlib.sha256(body.encode()).hexdigest(),source_trace_sha256=sha(BASE/"answers/native"/(name+".json"))))
            print("body ready",name,seconds,flush=True)
        body=read(bodyfile)["answer"]
        if stage=="citations": attach(name,prompt,body,messages,row)
        history.extend([dict(role="user",content=prompt),dict(role="assistant",content=body)])

def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage",choices=["check","answers","citations","timing"])
    cli.add_argument("--limit",type=int)
    cli.add_argument("--workers",type=int,default=2,choices=[1,2,3,4])
    args=cli.parse_args()
    questions,manifest,protocol=inputs()
    OUT.mkdir(exist_ok=True)
    protocol.update(engine="frozen mix context; deferred evidence",runner_sha256=sha(Path(__file__)),
                    deferred_code_sha256=sha(Path(deferred.__file__)))
    paired.write_once(OUT/"run_lock.json",protocol)
    if args.stage=="check":
        for q in questions:
            for i in range(1,len(q["turns"])+1):
                row=read(BASE/"answers/native"/f"{q['id']}.{i}.json")
                m=restore(next(c["messages"] for c in row["trace"]["calls"] if c["stage"]=="answer"))
                deferred.body_messages(m,[])
        print("Verified 30 questions, 38 archived contexts and attachment bytes.")
        return
    if args.stage=="timing": questions=[q for q in questions if q["id"] in TIMING_IDS]
    if args.limit: questions=questions[:args.limit]
    with paired.process_lock(OUT),ThreadPoolExecutor(max_workers=args.workers) as pool:
        for f in [pool.submit(answer_question,q,args.stage) for q in questions]: f.result()

if __name__=="__main__":
    main()

