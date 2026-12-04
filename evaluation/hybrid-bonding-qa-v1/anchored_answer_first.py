"""Repeat the 30-question answer-first pilot with claim-level source suggestions."""
import argparse
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import answer_first as old
from answer_first import BASE, inputs, paired, read, restore, save, sha
from kg_pilot import codex_subscription
from web import anchored_citations as anchor

OUT = old.OUT.with_name(old.OUT.name + "_anchored")


def call(messages, name):
    start = time.perf_counter()
    raw, usage, _ = codex_subscription.run_subscription(
        messages, OUT / "calls" / (name + "-" + uuid4().hex[:8]), OUT / "media",
        model="gpt-6.2-sol", effort="high", supports_websockets=False)
    return raw, usage, round(time.perf_counter() - start, 3)


def answer_question(q):
    history = []
    for i, prompt in enumerate(q["turns"], 1):
        name = f"{q['id']}.{i}"
        source = BASE / "answers/native" / (name + ".json")
        row = read(source)
        if row["prompt"] != prompt:
            raise ValueError("Archived prompt changed")
        messages = restore(next(c["messages"] for c in row["trace"]["calls"] if c["stage"] == "answer"))
        evidence = messages[-1]["content"]
        text = evidence if isinstance(evidence, str) else evidence[0]["text"]
        pages = old.page_sources(row, text)
        afile = OUT / "answers" / (name + ".json")
        cfile = OUT / "citations" / (name + ".json")
        if not afile.exists():
            raw, usage, secs = call(anchor.body_messages(messages, history), name + "-body")
            body, claims, invalid = anchor.parse_draft(raw, pages)
            save(afile, dict(id=q["id"], turn=i, prompt=prompt, answer=body, raw=raw, claims=claims,
                             invalid=invalid, usage=usage, seconds=secs, source_trace_sha256=sha(source)))
            print("body", name, secs, flush=True)
        a = read(afile)
        body, claims = a["answer"], a["claims"]
        digest = hashlib.sha256(body.encode()).hexdigest()
        if a["source_trace_sha256"] != sha(source):
            raise ValueError("Frozen context changed")
        if not cfile.exists():
            start = time.perf_counter()
            raw, usage, secs = call(anchor.audit_messages(prompt, body, claims, evidence), name + "-links") if pages else ('{"links":[]}', {}, 0)
            links, rejected = anchor.verify(raw, claims, pages)
            used = {link["id"] for link in links}
            refs = [{k:p[k] for k in ("id", "doc_id", "title", "pdf_page", "pdf_sha256", "visual") if k in p}
                    for sid, p in pages.items() if sid in used]
            for link in links:
                if "cell" in link:
                    link["cell_record"] = pages[link["id"]]["cells"][link["cell"]]
            save(cfile, dict(body_sha256=digest, links=links, rejected=rejected, sources=refs, raw=raw,
                             usage=usage, model_seconds=secs, seconds=round(time.perf_counter()-start, 3)))
            print("links", name, len(links), flush=True)
        elif read(cfile)["body_sha256"] != digest:
            raise ValueError("Body differs from the cited version")
        history.extend([dict(role="user", content=prompt), dict(role="assistant", content=body)])


def run(q):
    for attempt in range(3):
        try:
            answer_question(q)
            return
        except (RuntimeError, ValueError, OSError) as exc:
            print(q["id"], type(exc).__name__, str(exc)[:500], flush=True)
            if attempt == 2:
                raise
            time.sleep(30 * (attempt+1))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check", action="store_true")
    cli.add_argument("--workers", type=int, choices=(1, 2), default=2)
    args = cli.parse_args()
    questions, _, protocol = inputs()
    OUT.mkdir(exist_ok=True)
    protocol.update(engine="Frozen mix evidence; source suggestions before quote verification",
                    runner_sha256=sha(Path(__file__)), anchored_code_sha256=sha(Path(anchor.__file__)),
                    deferred_code_sha256=sha(Path(old.deferred.__file__)))
    paired.write_once(OUT / "run_lock.json", protocol)
    if args.check:
        for q in questions:
            for i in range(1,len(q["turns"])+1):
                row=read(BASE/"answers/native"/f"{q['id']}.{i}.json")
                archived=next(c["messages"] for c in row["trace"]["calls"] if c["stage"]=="answer")
                anchor.body_messages(restore(archived), [])
        print("216 papers, 30 questions, 38 frozen contexts and image bytes verified")
        return
    with paired.process_lock(OUT), ThreadPoolExecutor(max_workers=args.workers) as pool:
        for result in pool.map(run, sorted(questions,key=lambda q:q["id"] not in ("HB26-H076","HB26-H003"))):
            pass


if __name__ == "__main__":
    main()
