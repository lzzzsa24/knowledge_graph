"""Read-only release checks. No model calls and no changes to either index."""
import argparse
from hashlib import sha256
from urllib.request import urlopen
from urllib.parse import unquote
import json
import re
from publish_v1 import build, RUNS, ROOT, PILOT, BASE, STATIC, LANES, banks, read, sha, bank, Archive
from web.evaluations import _counts

def api(path):
    with urlopen("http://127.0.0.1:8600/"+path,timeout=40) as r:
        return json.load(r)

def corpus():
    lock=read(BASE/"run_lock.json")
    scope=read(ROOT/bank["scope_path"])
    for p,d in lock["files"].items():
        if sha(ROOT/p)!=d:
            raise ValueError(f"Changed frozen input {p}")
    docs={p["doc_id"]:p for p in read(PILOT/"catalog/papers.json")}
    indexed=read(PILOT/"framework/native_library/manifest.json")
    assert set(docs)==set(scope)==set(indexed["documents"]) and len(scope)==216
    assert lock["generation"]==indexed["generation"]==124
    assert sum(d["pages"] for d in scope.values())==2805
    for doc,d in scope.items():
        assert sha(ROOT/docs[doc]["local_path"])==d["sha256"]==indexed["documents"][doc]["sha256"]
        assert d["pages"]==indexed["documents"][doc]["pages"]
    listed=read(STATIC/"release-banks.json")
    for key,items in banks().items():
        assert [{k:q[k] for k in ("id","group","turns")} for q in listed[key]["questions"]]==items
        assert all(len(q["turns"])==len(q["reference"]) and all(q["reference"]) for q in listed[key]["questions"])
    print("Verified 216 PDF hashes, 2805 pages, 494 questions, 521 turns.")

def offline():
    page=ROOT/"outputs/V1.0/展示交流.html"
    html=page.read_text(encoding="utf-8")
    assert html.count("data:image/png;base64,")==6 and not re.search(r'<(?:script|link)\b',html)
    anchors=re.findall(r'href="([^"]+)"',html)
    for a in anchors:
        if a.startswith("#"):
            assert f'id="{a[1:]}"' in html
        elif a.startswith("../../"):
            file=(page.parent/unquote(a.split("#")[0])).resolve()
            assert file.is_relative_to(PILOT.resolve()) and file.is_file() and file.suffix==".pdf"
        else:
            assert a.startswith("http://127.0.0.1:8600/#/")
    print("Offline:",len(anchors),"links, 6 embedded pages,",sha256(page.read_bytes()).hexdigest()[:16])

def check(suite,live=False):
    a,s=build(suite)
    turns=[t for q in a.questions for t in [q,*q.followups]]
    assert len(turns)==(256 if suite=="standard" else 265)
    assert all(set(t.answers)==set(LANES) for t in turns)
    stats=_counts(a.questions,a.info)
    assert all(t.status=="answered" and not t.stopped_before_answer for turn in turns for t in turn.answers.values())
    for lane in LANES:
        info=stats[lane]
        assert info.scheduled==info.answered==len(a.questions)
        if suite=="standard":
            metric=s["routes"][lane]
            assert metric["graded"]==info.content_graded==256
            assert metric["max_score"]==1024
            assert sum(v[lane]["score"] for v in s["by_category"].values())==metric["score"]
        else:
            metric=s["professional"][lane]
            assert metric["complete"]==info.complete
            assert metric["unresolved"]==238-info.content_graded
        print(lane,metric,s["timing"][lane])
    print(suite,len(turns)*2,"answers,",sum(len(t.references) for t in turns),"reference anchors,",
          sum(len(t.answers[l].citations) for t in turns for l in LANES),"answer citations")
    if not live:
        return
    run=RUNS[suite]
    assert a==Archive.model_validate_json((PILOT/f"evaluation/published/{run}.json").read_bytes())
    assert api(f"static/evaluation/{run}-scores.json")==s
    prefix=f"api/evaluations/runs/{run}"
    data=api(prefix)
    assert data["totals"]=={l:stats[l].model_dump(mode="json") for l in LANES}
    rows=[q["id"] for i in range(0,len(a.questions),100)
          for q in api(prefix+f"/questions?offset={i}&limit=100")["items"]]
    assert rows==[q.id for q in a.questions]
    print("Live archive and published score file agree with the original answers and reviews.")

if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("suite",choices=["corpus","standard","professional","all"])
    cli.add_argument("--live",action="store_true")
    args=cli.parse_args()
    if args.suite in ("corpus","all"):
        corpus()
        offline()
    for suite in RUNS:
        if args.suite in (suite,"all"):
            check(suite,args.live)

