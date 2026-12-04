"""Blind, paired support grading for the fixed-answer page-review replay."""
import argparse
import base64
import hashlib
import io
import random
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from uuid import uuid4

from PIL import Image
import citation_replay as replay
import review_answer_first as grading
from citation_replay import BASE, OLD, OUT, call, inputs, paired, read, restore, save, sha
from web.citation_review import source_images


def add_image(images, raw):
    tag = hashlib.sha256(raw).hexdigest()[:20]
    images[tag] = raw
    return tag


def prepare(question, reviewer, aspect, images, *, reference=OLD):
    order = ["old", "new"]
    random.SystemRandom().shuffle(order)
    versions = {lane: [] for lane in order}
    for n in range(1, len(question["turns"]) + 1):
        name = f"{question['id']}.{n}.json"
        body = read(OLD/"answers"/name)["answer"]
        pair = {lane: read(root/"citations"/name) for lane, root in (("old", reference), ("new", OUT))}
        row = read(BASE/"answers/native"/name)
        evidence = restore(next(c["messages"] for c in row["trace"]["calls"] if c["stage"] == "answer"))[-1]["content"]
        crops = source_images(evidence, {p["id"]:p for c in pair.values() for p in c["sources"]})
        visual_pages = {(p["doc_id"], p["pdf_page"]) for c in pair.values() for p in c["sources"]
                        if p.get("visual") or any(l.get("visual") and l["id"] == p["id"] for l in c["links"])}
        for lane in order:
            c = pair[lane]
            assert hashlib.sha256(body.encode()).hexdigest() == c["body_sha256"]
            by_page = {}
            for ref in c["sources"]:
                links = [l for l in c["links"] if l["id"] == ref["id"] and not l.get("supplement")]
                if not links:
                    continue
                doc, page = key = (ref["doc_id"], ref["pdf_page"])
                if key not in by_page:
                    text, img = reviewer.page(doc, page, key in visual_pages)
                    entry = dict(title=ref["title"], doc=doc, page=page, original_text=text, claims=[])
                    by_page[key] = entry
                    if img:
                        entry["image_id"] = add_image(images, img)
                entry = by_page[key]
                for link in links:
                    witness = dict(claim=body[link["start"]:link["end"]], quote=link.get("quote"),
                                   cell=link.get("cell_record"), region=link.get("region"))
                    image = crops.get(link["id"])
                    if link.get("visual") and image and image[0] == "crop":
                        binary = base64.b64decode(image[1]["image_url"]["url"].split(",", 1)[1])
                        buffer = io.BytesIO()
                        with Image.open(io.BytesIO(binary)) as crop:
                            crop.convert("RGB").save(buffer, format="PNG")
                        witness["crop_image_id"] = add_image(images, buffer.getvalue())
                    entry["claims"].append(witness)
            versions[lane].append(dict(answer=body, references=list(by_page.values())))
    return {uuid4().hex[:10]: (lane, versions[lane]) for lane in order}


def main():
    global OUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targeted", action="store_true")
    args = parser.parse_args()
    reference = OLD
    if args.targeted:
        reference = replay.PAGE_REVIEW
        OUT = replay.OUT = replay.TARGETED
    questions, _, _ = inputs()
    reviewer = grading.rubric.Review()
    paired.write_once(OUT/"grading_lock.json", dict(replay_lock=sha(OUT/"run_lock.json"), code=sha(Path(__file__)),
        rubric=sha(Path(grading.__file__)), lanes=["old","new"], model="gpt-6.2-sol", effort="high"))
    judge = partial(grading.judge_batch, prepare_cases=partial(prepare, reference=reference), complete=call, output=OUT)
    def batch(qs, i):
        grading.safe(judge, qs, reviewer, "support", i)
        print("graded", i, [q["id"] for q in qs], flush=True)
    while True:
        jobs = []
        done = 0
        for i in (1, 2, 3):
            ready = []
            for q in questions:
                files = [OUT/"grades/support"/f"{q['id']}.{k}.json" for k in (1, 2, 3)]
                if files[i-1].exists():
                    done += i == 3
                    continue
                if not all((OUT/"citations"/f"{q['id']}.{n}.json").exists() for n in range(1,len(q["turns"])+1)):
                    continue
                if i == 3:
                    if not all(f.exists() for f in files[:2]):
                        continue
                    a,b = [read(f)["votes"] for f in files[:2]]
                    if all([x["verdict"] for x in a[k]] == [x["verdict"] for x in b[k]] for k in a):
                        done += 1
                        continue
                ready.append(q)
            # Avoid giant image payloads on multi-turn or visually dense questions.
            jobs.extend((ready[j:j+1],i) for j in range(len(ready)))
        if done == len(questions):
            break
        if not jobs:
            time.sleep(12)
            continue
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(batch, qs, i) for qs,i in jobs]
            for f in futures:
                f.result()
    print("38 paired support grades complete", flush=True)


if __name__ == "__main__":
    main()

