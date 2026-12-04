"""Replay the frozen pilot with RAG-Anything's own answer path."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from kg_pilot import codex_subscription
from kg_pilot.native_query import reader


spec = spec_from_file_location("paired_protocol", HERE / "run.py")
paired = module_from_spec(spec)
spec.loader.exec_module(paired)
PILOT = paired.PILOT
BASE = PILOT / "evaluation/private/hybrid_bonding_qa_2026-12-02.2_paired"
OUT = BASE.with_name("hybrid_bonding_qa_2026-12-02.2_native_direct")
PARAMS = dict(mode="mix", enable_rerank=False, top_k=16, chunk_top_k=14,
              max_total_tokens=5600, max_entity_tokens=850, max_relation_tokens=850)
ASSET_ROOTS = [PILOT / directory for directory in ("framework/native_library", "benchmarks", "parsed")]
read, sha, save = paired.read, paired.sha, paired.product_run.save


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def inputs():
    bank = read(HERE / "bank.json")
    frozen = read(BASE / "run_lock.json")
    scope_path = ROOT / bank["scope_path"]
    manifest_path = paired.product_run.MANIFEST
    for path in (HERE / "bank.json", HERE / bank["review_file"], scope_path, manifest_path):
        if sha(path) != frozen["files"][str(path.relative_to(ROOT))]:
            raise ValueError(f"Frozen input changed: {path}")
    manifest = read(manifest_path)
    scope = read(scope_path)
    if set(scope) != set(manifest["documents"]) or len(scope) != 216 or manifest["generation"] != 124:
        raise ValueError("Expected the same generation 124 and 216 available PDFs")
    by_id = {question["id"]: question for question in bank["questions"]}
    questions = [by_id[qid] for qid in frozen["pilot_ids"]]
    if (len(questions), sum(len(q["turns"]) for q in questions)) != (30, 38):
        raise ValueError("Pilot selection changed")
    frozen_answers = {}
    for question in questions:
        qid = question["id"]
        paths = [BASE / "answers/native" / f"{qid}.{turn}.json"
                 for turn in range(1, len(question["turns"]) + 1)]
        hashes = [sha(path) for path in paths]
        if hashes != read(BASE / "grades" / f"{qid}.json")["answer_sha256"]["native"]:
            raise ValueError(f"Baseline answer changed: {qid}")
        frozen_answers[qid] = hashes
    protocol = dict(edition=bank["edition"], baseline=str(BASE.relative_to(ROOT)),
                    baseline_answers=frozen_answers, model=frozen["model"], effort=frozen["effort"],
                    generation=frozen["generation"], manifest_sha256=frozen["manifest_sha256"],
                    available_documents=len(scope), question_count=30, turn_count=38,
                    engine="RAGAnything.aquery", parameters=PARAMS, native_vlm=True,
                    runner_sha256=sha(Path(__file__)),
                    packages={name: version(name) for name in ("raganything", "lightrag-hku")},
                    source_sha256={p: sha(ROOT / p) for p in (
                        "src/kg_pilot/native_query.py", "src/kg_pilot/native_query_index.py",
                        "src/kg_pilot/codex_subscription.py")})
    return questions, manifest, protocol


def provenance(data, locators, crops):
    references = []
    for item in data.get("references", []):
        label, path = str(item["reference_id"]), item["file_path"]
        location = locators.get(path)
        row = dict(label=label, locator=path)
        if location:
            doc, start, end, chunk = location
            row.update(doc_id=doc, start_page=start, end_page=end,
                       visual=chunk in crops, chunk_id=chunk)
        references.append(row)
    return references


def direct_reply(question, history, manifest, protocol, label):
    stages, retrievals = [], []

    def complete(stage, messages):
        started = time.perf_counter()
        call = OUT / "calls" / f"{label}-{len(stages)}-{uuid4().hex[:8]}"
        body, usage, _ = codex_subscription.run_subscription(
            messages, call, OUT / "media", model=protocol["model"], effort=protocol["effort"],
            supports_websockets=False)
        archive = paired.product_run.archive_messages(messages)
        stages.append(dict(stage=stage, messages=archive, raw=body, usage=usage,
                           seconds=round(time.perf_counter() - started, 2)))
        return body

    async def model(prompt, system_prompt=None, history_messages=None, keyword_extraction=False, **kwargs):
        messages = []
        if system_prompt:
            messages.append(dict(role="system", content=system_prompt))
        messages.extend(history_messages or [])
        messages.append(dict(role="user", content=prompt))
        stage = "keywords" if keyword_extraction else "native_text_answer"
        return await asyncio.to_thread(complete, stage, messages)

    async def vision(prompt, system_prompt=None, messages=None, **kwargs):
        if messages is None:
            messages = ([dict(role="system", content=system_prompt)] if system_prompt else [])
            messages.append(dict(role="user", content=prompt))
        return await asyncio.to_thread(complete, "native_vision_answer", messages)

    async def execute():
        # The benchmark uses the same read-only index projection as the paired
        # run, with all documents available on every turn.
        async with reader._borrow(PILOT, manifest, manifest["documents"]) as projection:
            if not projection.app._parser_installation_checked:
                initialized = await projection.app._ensure_lightrag_initialized()
                if not initialized.get("success"):
                    raise RuntimeError(f"RAG-Anything initialization failed: {initialized.get('error')}")
            # The upstream VLM wrapper stores image buffers on the instance.
            # Keep those buffers and the tracing hooks local to this request.
            app = copy(projection.app)
            app.lightrag = copy(projection.app.lightrag)
            app.vision_model_func = vision
            original = app.lightrag.aquery_llm

            async def observed(q, param, system_prompt=None):
                if system_prompt is not None:
                    raise ValueError("Unexpected custom generation prompt")
                result = await original(q, param, system_prompt)
                data = result.get("data", {})
                retrievals.append({
                    "only_need_prompt": param.only_need_prompt, "status": result.get("status"),
                    "references": provenance(data, projection.locators, projection.crop_digests),
                    "counts": {key: len(data.get(key, ())) for key in ("chunks", "entities", "relationships")},
                })
                return result

            app.lightrag.aquery_llm = observed
            # Let RAG-Anything itself choose the visual or text response path.
            return await app.aquery(question, conversation_history=history, model_func=model,
                                    extra_safe_dirs=[str(path) for path in ASSET_ROOTS], **PARAMS)

    started = time.perf_counter()
    reply = reader._submit(execute())
    seconds = round(time.perf_counter() - started, 2)
    if not isinstance(reply, str) or not reply.strip() or not retrievals:
        raise RuntimeError("Native mix returned an empty answer")
    return dict(answer=reply, seconds=seconds, calls=stages, retrievals=retrievals)


def run_question(question, manifest, protocol):
    from lightrag.prompt import PROMPTS

    qid = question["id"]
    history = []
    for turn, prompt in enumerate(question["turns"], 1):
        target = OUT / "answers" / f"{qid}.{turn}.json"
        if not target.exists():
            for attempt in range(2):
                started = utc_now()
                try:
                    if sha(paired.product_run.MANIFEST) != protocol["manifest_sha256"]:
                        raise ValueError("Published generation changed during the replay")
                    result = direct_reply(prompt, history, manifest, protocol, f"{qid}.{turn}")
                except (RuntimeError, OSError) as error:
                    failure = dict(id=qid, turn=turn, error=str(error), started=started, finished=utc_now())
                    save(OUT / "attempts" / f"{qid}.{turn}.{uuid4().hex[:8]}.json", failure)
                    print("attempt failed", qid, turn, str(error)[:420], flush=True)
                    if not attempt:
                        time.sleep(15)
                        continue
                    raise
                result["status"] = "no_context" if result["answer"] == PROMPTS["fail_response"] else "answered"
                row = dict(id=qid, turn=turn, prompt=prompt, started=started, finished=utc_now(), **result)
                save(target, row)
                stages = [call["stage"] for call in row["calls"]]
                print(qid, turn, row["status"], row["seconds"], stages, flush=True)
                break
        row = read(target)
        if (row["id"], row["turn"], row["prompt"]) != (qid, turn, prompt):
            raise ValueError(f"Different question in checkpoint: {target}")
        history.extend([dict(role="user", content=prompt), dict(role="assistant", content=row["answer"])])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    questions, manifest, protocol = inputs()
    print(json.dumps({k: v for k, v in protocol.items() if k != "baseline_answers"},
                     ensure_ascii=False), flush=True)
    if args.check:
        return
    OUT.mkdir(exist_ok=True)
    lock = OUT / "run_lock.json"
    with paired.process_lock(OUT):
        if lock.exists():
            if read(lock) != protocol:
                raise ValueError("Replay inputs changed")
        else:
            save(lock, protocol)
        paired.configure_runtime(OUT)
        os.chdir(OUT / "temp")
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for start in range(0, len(questions), args.workers):
                tasks = [pool.submit(run_question, q, manifest, protocol)
                         for q in questions[start:start + args.workers]]
                for task in tasks:
                    task.result()
    print("Completed 30 questions and 38 turns", flush=True)


if __name__ == "__main__":
    main()
