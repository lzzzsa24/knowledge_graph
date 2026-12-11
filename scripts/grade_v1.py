"""Grade completed pairs while the V1.0 runner continues, with independent judge checkpoints."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from hashlib import sha256
from itertools import batched
from pathlib import Path
import argparse
import time

from run_v1 import BASE, BANK, ROOT, LANES, OLD_SUITE, PILOT, banks, paired, read, save, sha, load_inputs
import grade_standard_benchmark as standard
import review as professional

STANDARD = BASE/"standard"
PROFESSIONAL = BASE/"professional"
MEDIA = BASE/"answers/media"
bank = read(BANK)
rules = read(OLD_SUITE/bank["review_file"])["items"]
scope = read(ROOT/bank["scope_path"])
catalog = {p["doc_id"]:p for p in read(PILOT/"catalog/papers.json")}
questions, rubrics = load_inputs()
numeric = read(standard.NUMERIC)["题目"]
by_id = {q["id"]:q for q in questions}


def professional_packet(item, rows):
    # Reuse the three-level rubric and the original validation of independent studies.
    candidates, images, links = [], {}, {}
    for lane, turns in rows.items():
        token=sha256(("release-v1/"+item["id"]+"/"+lane).encode()).hexdigest()[:12]
        links[token]=dict(lane=lane,hashes=[digest for _,digest in turns])
        candidate=dict(token=token,turns=[])
        for row,_ in turns:
            pages=[]
            for page in standard.originals(row,scope,catalog):
                for sid,quote in page.get("aliases",{page["label"]:page["quoted"]}).items():
                    pages.append(dict(label=f"{row['turn']}:{sid}",doc_id=page["doc_id"],page=page["pdf_page"],
                        title=page["title"],original_text=page["text"],verified_quote=quote,
                        text_truncated=page["text_truncated"]))
            crops=[]
            for crop in standard.answer_crops(row):
                tag=crop["sha256"][:20]
                raw=(MEDIA/crop["sha256"]).read_bytes()
                if sha256(raw).hexdigest()!=crop["sha256"]:
                    raise ValueError("裁图校验失败")
                images[tag]=raw
                crops.append(dict(image_id=tag,label=f"{row['turn']}:{crop['label']}",
                                  page=crop["pdf_page"],doc_id=crop["doc_id"],caption=crop["caption"]))
            candidate["turns"].append(dict(answer=row["result"]["answer"],cited_pages=pages,answer_crops=crops))
        candidates.append(candidate)
    candidates.sort(key=lambda c:c["token"])
    return candidates,images,links


class ReleaseJudge(professional.Review):
    def __init__(self,dest,judge):
        self.output=dest
        self.lock=dict(model=standard.JUDGES[judge],effort=standard.EFFORT)


def grade_professional(item,rows,judge):
    dest=PROFESSIONAL/"grades"/item["id"]/judge
    reviewer=ReleaseJudge(dest,judge)
    entries,images,keys=professional_packet(item,rows)
    if judge=="J2":
        entries.reverse()
    rule=rules[item["id"]]
    save(dest/"input.json",dict(**reviewer.lock,keys=keys,entries=entries,rule=rule,questions=item["turns"],
                                prompt=professional.POLICY))
    results,usage=reviewer.adjudicate(item["id"],item["turns"],rule,entries,images)
    for result in results.values():
        for turn in result["turns"]:
            if not isinstance(turn.get("reason"),str) or not turn["reason"].strip():
                raise ValueError("缺少判分说明")
    save(dest/"result.json",dict(grades={keys[token]["lane"]:result for token,result in results.items()},usage=usage))


def batches():
    for i,group in enumerate(batched(questions,4),1):
        yield STANDARD,f"batch-{i:02}",[dict(id=q["id"],turns=[q["题面"]]) for q in group]
    for item in banks()["professional"]:
        yield PROFESSIONAL,item["id"],[item]


def grade(folder,group,items,judge):
    data=[]
    for q in items:
        rows={l:[] for l in LANES}
        for lane in LANES:
            for n,prompt in enumerate(q["turns"],1):
                path=folder/"answers"/lane/f"{q['id']}.{n}.json"
                row=read(path)
                if (row["prompt"],row["status"],row["lane"],row["turn"])!=(prompt,"answered",lane,n):
                    raise ValueError(f"答卷版本不符 {path}")
                rows[lane].append((row,sha(path)))
        data.append(rows)
    if folder==PROFESSIONAL:
        grade_professional(items[0],data[0],judge)
    else:
        packed=[{l:v[0] for l,v in r.items()} for r in data]
        entries,keys=standard.packet([by_id[q["id"]] for q in items],rubrics,packed,scope,catalog,numeric)
        if len(keys)!=len(items)*2:
            raise ValueError("答卷缺失")
        standard.score(group,judge,entries,keys,folder,MEDIA)


def run(workers,follow):
    pending={(path,name,j):items for path,name,items in batches() for j in standard.JUDGES
             if not (path/"grades"/name/j/"result.json").is_file()}
    failures={}
    active={}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or active:
            if (BASE/"pause").exists():
                break
            running=follow and professional.answer_process_running(BASE)
            for key in list(pending):
                if len(active)>=workers:
                    break
                folder,name,j=key
                items=pending[key]
                if all((folder/"answers"/l/f"{q['id']}.{len(q['turns'])}.json").is_file() for q in items for l in LANES):
                    active[pool.submit(grade,folder,name,items,j)]=key,pending.pop(key)
            if not active:
                if not running:
                    break
                time.sleep(10)
                continue
            for task in wait(active,timeout=15,return_when=FIRST_COMPLETED).done:
                key,items=active.pop(task)
                if error:=task.exception():
                    folder,name,j=key
                    count=failures.get(key,0)+1
                    failures[key]=count
                    save(folder/"grades"/name/j/f"error-v1-{count}.json",{"error":str(error)[:500]})
                    print(name,j,str(error)[:200],flush=True)
                    if "usage limit" in str(error).lower():
                        raise error
                    if count<3:
                        pending[key]=items
    missing=[(name,j) for folder,name,items in batches() for j in standard.JUDGES
             if not (folder/"grades"/name/j/"result.json").exists()]
    print("Missing",len(missing),missing[:8],flush=True)
    if missing and follow:
        raise SystemExit(1)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--workers",type=int,default=5,choices=range(1,13))
    cli.add_argument("--follow",action="store_true")
    args=cli.parse_args()
    folder=BASE/"judging"
    folder.mkdir(exist_ok=True,parents=True)
    with paired.process_lock(folder):
        paired.write_once(folder/"protocol.json",dict(models=standard.JUDGES,effort=standard.EFFORT,
            standard=sha(Path(standard.__file__)),professional=sha(Path(professional.__file__)),
            script=sha(Path(__file__)),runner=sha(BASE/"run_lock.json")))
        run(args.workers,args.follow)

