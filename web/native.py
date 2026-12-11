"""Read the published native index and ground subscription answers on physical PDF pages."""
from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import subprocess
import sys
import threading
from functools import lru_cache
from itertools import zip_longest
from pathlib import Path

import psutil
import pymupdf

from kg_pilot import native_library, native_query_cache
from kg_pilot import decoration_filter
from kg_pilot import qa
from kg_pilot import numbered_objects
from kg_pilot import cross_paper
from kg_pilot.effective_evidence import FIELD, load_effective_evidence
from kg_pilot.framework_qa import MANUAL_PAGE
from kg_pilot.page_quotes import check_spans, merge_repair, text_blocks
from kg_pilot.native_pages import page_plan
from kg_pilot.native_readiness import preflight_receipt
from kg_pilot.pipeline import read_json
from kg_pilot.qa import QAError, _requested_papers, normalize_history, validate_answer
from kg_pilot.retrieval import retrieval_model


_control_lock = threading.Lock()
_commands = {}


def queue_command(pilot, action):
    """Delegate an explicit local click to the same resumable scheduler as the .cmd files."""
    flags = {"resume": ["--resume", "--wait-for-reset"], "pause": ["--pause"]}
    root = native_library.directory(pilot)
    with _control_lock:
        previous = _commands.get(action)
        if previous and previous.poll() is None:
            return
        other = _commands.get("pause")
        if action == "resume" and other and other.poll() is None:
            raise ValueError("队列正在保存检查点，请等暂停完成后再继续。")
        runner = Path(__file__).resolve().parents[1] / "scripts/run_native_library.py"
        with (root / "web-queue.log").open("ab") as log:
            _commands[action] = subprocess.Popen([sys.executable, "-X", "utf8", "-u", str(runner), *flags[action]],
                cwd=runner.parents[1], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


@lru_cache(maxsize=96)
def _parsed_counts(path, sha, modified):
    parsed = read_json(path)
    if parsed.get("identity", {}).get("sha256") != sha:
        return None
    return len(parsed["pages"]), sum(i["type"] in {"image", "table", "equation"} for i in parsed["items"])


def _gallery_path(root, doc_id, sha):
    mixed = root / "documents" / doc_id / "mixed-parse.json"
    review = mixed.with_name("crop-review.json")
    if review.is_file() and (not mixed.is_file() or review.stat().st_mtime_ns > mixed.stat().st_mtime_ns):
        if _review_status(review,review.stat().st_mtime_ns).get("revision")==sha:
            return review
    if mixed.is_file():
        return mixed
    return root / "legacy_gallery" / doc_id / sha / "regions.json"


@lru_cache(maxsize=96)
def _review_status(path, modified):
    from kg_pilot.native_crop_review import needs_followup, needs_repair

    data=read_json(path)
    return {**{k:data.get(k) for k in ("status","selected_pages","held","revision")},
            "awaiting_followup":needs_followup(data, data.get("revision")),
            "awaiting_repair":needs_repair(data, data.get("revision")),
            "repair_pages":[{"page":p["page"],"status":p["status"],"reason":p.get("reason")}
                            for p in data.get("llm_repair", {}).get("pages", [])],
            "visual_items":sum(not i.get("filter_reason") for i in data.get("items",[]))}


def _document_regions(pilot, doc_id):
    root = native_library.directory(pilot)
    row = next((r for r in read_json(root / "queue.json")["documents"] if r["id"] == doc_id), None)
    if row is None:
        raise FileNotFoundError
    path = _gallery_path(root, doc_id, row["sha256"])
    return row, path, _indexed_regions(path, row["sha256"], path.stat().st_mtime_ns)


def region_list(pilot, doc_id):
    row, path, regions = _document_regions(pilot, doc_id)
    result = {"doc_id": doc_id, "title": row["title"], "pages": row["pages"], "revision": row["sha256"],
              "items": [], "skipped":[]}
    report=path.with_name("crop-review.json")
    if report.is_file():
        audit=_review_status(report,report.stat().st_mtime_ns)
        if audit["revision"]==row["sha256"]:
            result["crop_review"]=audit
    reviewed = read_json(Path(decoration_filter.__file__).with_name("publication_decorations.json"))
    templates = decoration_filter.visual_templates(reviewed)
    for item in regions:
        public = {k:v for k,v in item.items() if k not in {"path","footnote","grid_text"}}
        if item.get("footnote"):
            note=item["footnote"]
            public["footnote"]=" ".join(note) if isinstance(note,list) else note
            label="表注" if item["kind"]=="table" else "附注"
            public["caption"]=(public["caption"]+"　"+label+"："+public["footnote"]).strip()
        if not item.get("reason"):
            crop = item["path"].resolve()
            if crop.parent == (path.parent / "original-regions").resolve():
                public["current_decoration"] = decoration_filter.decoration_reason(
                    {"type":item["kind"], "page_idx":item["page"]-1, "image_sha256":item["sha256"], "img_path":crop,
                     "image_caption":item["caption"], "image_footnote":item["footnote"]}, reviewed, templates,
                    pdf_sha=row["sha256"])
        result["skipped" if item.get("reason") else "items"].append(public)
    return result


@lru_cache(maxsize=16)
def _indexed_regions(path, sha, modified):
    data = read_json(path)
    revision=data["revision"] if path.name=="crop-review.json" else data["identity"]["sha256"]
    if revision != sha:
        raise ValueError("PDF revision mismatch")
    regions = []
    for item in [*data["items"], *data.get("skipped_decorations", [])]:
        kind = item["type"]
        if kind not in {"image", "table", "equation"}:
            continue
        captions = item.get(kind + "_caption") or []
        regions.append({"kind":kind, "page":item["page_idx"] + 1, "sha256":item["image_sha256"],
                        "caption":" ".join(captions) if isinstance(captions, list) else str(captions),
                        "path":Path(item["img_path"]), "reason":item.get("reason") or item.get("filter_reason"),
                        "footnote":item.get(kind + "_footnote"),
                        "grid_text":item.get("table_body"),
                        "preview_source":item.get("preview_source")})
    return regions


def region_bytes(pilot, doc_id, digest, revision=None):
    row, manifest_path, regions = _document_regions(pilot, doc_id)
    if revision is not None and row["sha256"] != revision:
        raise ValueError("PDF revision mismatch")
    item = next((r for r in regions if r["sha256"] == digest), None)
    if item is None:
        raise FileNotFoundError
    image = item["path"].resolve(strict=True)
    if image.suffix.lower() != ".png" or image.parent != (manifest_path.parent / "original-regions").resolve():
        raise ValueError("Invalid crop path")
    content = image.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("Crop hash mismatch")
    return content


def numbered_targets(pilot, question, papers, documents):
    requested = numbered_objects.labels(question)
    if not requested:
        return []
    catalog = {d:papers[d] for d in documents if d in papers and papers[d]["sha256"] == documents[d]["sha256"]}
    targets = []
    for doc in numbered_objects.ranked_papers(question, catalog):
        sha = catalog[doc]["sha256"]
        path = _gallery_path(native_library.directory(pilot), doc, sha)
        try:
            regions = _indexed_regions(path, sha, path.stat().st_mtime_ns)
        except (FileNotFoundError, ValueError):
            regions = []
        table_path = pilot / "parsed" / doc / "tables.json"
        tables = read_json(table_path) if any(k == "table" for k,_ in requested) and table_path.is_file() else []
        for kind, num in requested:
            label = ("图 " if kind == "image" else "表 ") + num
            selected = {}
            for region in regions:
                if region["kind"] != kind or region["reason"] or (kind,num) not in numbered_objects.labels(region["caption"], caption=True):
                    continue
                # Use the same revision, directory and byte checks as the gallery.
                try:
                    image = region_bytes(pilot, doc, region["sha256"], sha)
                except (OSError, ValueError):
                    continue
                grids = numbered_objects.markdown_grids(region["grid_text"]) if kind == "table" else []
                selected.setdefault(region["page"], []).append(dict(caption=region["caption"], digest=region["sha256"],
                    image=image, grids=grids, cells=numbered_objects.cell_records(grids)))
            for table in tables:
                if table.get("document_sha256") != sha or table.get("doc_id") != doc or (
                    kind, num) not in numbered_objects.labels(table.get("table_label") or table.get("table_caption"), caption=True):
                    continue
                grid = [table.get("columns") or [], *(table.get("rows") or [])]
                if not grid[0] or any(len(r)!=len(grid[0]) for r in grid):
                    continue
                items = selected.setdefault(table["pdf_page"], [])
                if not items:
                    items.append(dict(caption=table.get("table_caption") or label))
                if len(items) == 1:
                    items[0].update(grids=[grid], cells=numbered_objects.cell_records([grid], table.get("cell_bboxes")))
            if not selected:
                for n, caption in numbered_objects.caption_pages(pilot/"parsed"/doc/"elements.jsonl", doc, sha, (kind,num)):
                    selected[n] = [dict(caption=caption)]
            for page, items in selected.items():
                for item in items:
                    targets.append(dict(doc_id=doc, pdf_page=page, label=label, kind=kind, **item))
    return targets


def _paper_elapsed(job, sha, lane, published, observed):
    durations = []
    for phase in ("crops", "prepare", "publish"):
        path = job / f"lane-{phase}.json"
        record = read_json(path) if path.is_file() else {}
        if record.get("sha256") != sha:
            record = {}
        active = (lane.get("phase")==phase and lane.get("status")=="running"
                  and lane.get("sha256",sha)==sha)
        if active and (not record or (lane.get("pid") and lane["pid"]!=record.get("pid"))):
            record = lane
        seconds = native_library.recorded_seconds(record, until=observed if active else None)
        if phase=="publish" and published and not record.get("finished") and published.get("seconds") is not None:
            seconds = (record.get("prior_seconds") or 0) + published["seconds"]
        if seconds is not None:
            durations.append(seconds)
    return int(sum(durations)) if durations else None


def _paper_progress(root, row, lane, published=None, *, observed=None):
    doc, sha = row["id"], row["sha256"]
    result = {"doc_id": doc, "title": row["title"], "pages": row["pages"], "status": lane.get("status", "queued"),
              "stage": "queued", "milestones": 0, "parsed_pages": None, "visual_items": None, "responses": 0}
    job = root / "documents" / doc
    result["elapsed_seconds"] = _paper_elapsed(job,sha,lane,published,observed or native_library.now())
    if published:
        return {**result, "stage":"published", "milestones":3, "parsed_pages":published["pages"], "chunks":published["chunks"]}
    if not job.is_dir():
        return result
    parsed_path = job / "mixed-parse.json"
    try:
        counts = _parsed_counts(parsed_path, sha, parsed_path.stat().st_mtime_ns)
    except FileNotFoundError:
        counts = None
    if counts:
        result.update(parsed_pages=counts[0], visual_items=counts[1], milestones=1)
    prepare = job / "lane-prepare.json"
    ready = read_json(prepare) if prepare.is_file() else {}
    preflight = preflight_receipt(job, sha)
    prepared = (ready.get("sha256") == sha and ready.get("status") == "prepared"
                and ready.get("mode") != "workspace_preflight")
    current = job / "index-stage.json"
    marker = read_json(current) if current.is_file() else {}
    if marker.get("sha256") != sha or marker.get("at", "") < lane.get("started", ""):
        marker = {}
    if prepared or marker.get("stage") == "verified":
        result["milestones"] = 2
    if counts or marker or ready.get("sha256") == sha or lane.get("sha256") == sha:
        result["responses"] = sum(1 for _ in (job / "responses").glob("*.json"))
    if lane.get("status") == "running":
        result["stage"] = marker.get("stage") or ("indexing" if counts else "parsing")
        if lane.get("phase") == "publish" and prepared and lane.get("mode") != "workspace":
            result["stage"] = "merging"
        if marker.get("stage") == "verified" and lane.get("phase") == "publish":
            result["stage"] = "batch_verified" if lane.get("mode") == "workspace" else "publishing"
    elif lane.get("status") == "interrupted":
        result["stage"] = "interrupted"
    elif preflight.get("status") == "needs_review":
        result["stage"] = "preflight_review_held"
        result["review_issue"] = preflight.get("error", "").removeprefix("预处理待复核：")
    elif preflight.get("status") == "ready":
        result["stage"] = "batch_ready"
    elif prepared:
        result["stage"] = "prepared"
    elif result["milestones"] or result["responses"]:
        result["stage"] = "saved"
    review=job/"crop-review.json"
    if review.is_file():
        audit=_review_status(review,review.stat().st_mtime_ns)
        if audit["revision"]==sha:
            result["has_regions"]=True
            if not counts:
                result.update(visual_items=audit["visual_items"], parsed_pages=row["pages"])
                if result["stage"]=="queued":
                    result["stage"]="saved"
            if audit["status"]=="needs_review":
                if lane.get("status") != "running":
                    result["stage"]="crop_review_held"
                if audit.get("awaiting_followup"):
                    result["review_issue"]="等候自动复核" if lane.get("status") != "running" else "正在复核已标记问题"
                elif audit.get("awaiting_repair"):
                    result["review_issue"]="等候自动修复" if lane.get("status") != "running" else "正在按原页修复并复验"
                elif audit.get("repair_pages"):
                    result["review_issue"] = f"自动修复后仍有 {len(audit['held'])} 项疑点"
                elif audit.get("held"):
                    result["review_issue"] = f"复核后仍有 {len(audit['held'])} 项疑点"
    if lane.get("phase")=="crops" and lane.get("status")=="running":
        result["stage"]="crop_review"
    return result


def status(pilot, *, progress=False):
    root = native_library.directory(pilot)
    state = native_library.state(pilot)
    manifest = read_json(root / "manifest.json")
    scheduler = read_json(root / "scheduler.json") if (root / "scheduler.json").is_file() else {}
    phase = scheduler.get("status", "idle")
    identity_path = root / "scheduler_process.json"
    identity = read_json(identity_path) if identity_path.is_file() else {}
    if phase in {"running", "waiting_for_subscription_reset"}:
        try:
            if not identity:
                raise FileNotFoundError
            if abs(psutil.Process(identity["pid"]).create_time() - identity["created"]) > 0.1:
                phase = "interrupted"
        except (FileNotFoundError, psutil.NoSuchProcess):
            phase = "interrupted"
        except psutil.AccessDenied:
            pass
    if state["pause_requested"]:
        phase = "pausing" if phase == "running" else "paused"
    selection=state.get("selection")
    if selection:
        phase="pausing" if selection["pausing"] else "running"
    with _control_lock:
        if _commands.get("pause") and _commands["pause"].poll() is None:
            phase = "pausing"
        elif phase in {"paused", "idle", "pass_complete", "waiting_for_review", "needs_attention", "interrupted"} and _commands.get("resume") and _commands["resume"].poll() is None:
            phase = "starting"
    docs = manifest["documents"]
    active = [lane for lane in state.get("queue_lanes", []) if lane.get("doc_id") not in docs
              and not (lane.get("prefetch") and lane["status"] in {"prepared", "interrupted"})
              ] if phase in {"running", "pausing"} else []
    subscription = qa.subscription_status()
    reset_at = scheduler.get("reset_at_unix")
    quota = subscription["quota"]
    if phase == "waiting_for_subscription_reset" and type(reset_at) is int and reset_at > 0:
        quota = {"status": "waiting_for_reset", "reset_at": reset_at}
    result = {
        **subscription,
        "quota": quota,
        "next_subscription": {key: subscription[key] for key in ("provider_id", "provider", "model", "effort")},
        "published": len(docs), "catalog": state["catalog"], "pending": state["pending"],
        "held": state["held"], "phase": phase, "generation": manifest["generation"],
        "updated": manifest.get("updated"), "cli_available": subscription["available"],
        "concurrency": state["queue_document_concurrency"],
        "max_concurrency": native_library.MAX_DOCUMENT_CONCURRENCY,
        "active_limit": scheduler.get("document_concurrency") if phase in {"running", "pausing"} else None,
        "batch_stage": scheduler.get("stage") if active else None,
        "shared_workspace": identity.get("scheduling") == "shared_workspace" or any(lane.get("mode") == "workspace" for lane in active),
        "legacy_runner": phase in {"running","waiting_for_subscription_reset","pausing"} and not identity.get("reads_group_settings"),
        "active": [{"doc_id": lane["doc_id"], "status": lane["status"]} for lane in active if lane.get("doc_id")],
        "documents": [{"doc_id": doc, "title": entry["title"], "pages": entry["pages"],
                       "pdf_sha256": entry["sha256"], "chunks": entry["chunks"]} for doc, entry in docs.items()],
    }
    if selection:
        result.update(scope="selected_documents",global_queue_paused=state["pause_requested"],
                      concurrency=selection["concurrency"],active_limit=selection["concurrency"],
                      max_concurrency=None,legacy_runner=False)
    if progress:
        observed = native_library.now()
        started = selection.get("started") if selection else identity.get("at")
        finish = None
        if phase in {"running","pausing","waiting_for_subscription_reset"}:
            finish = observed
        elif scheduler.get("status") in {"pass_complete","paused","needs_attention","waiting_for_review"}:
            finish = scheduler.get("at")
        if not selection and phase not in {"running","pausing","waiting_for_subscription_reset"}:
            for name in ("selected-progress.json","crop-progress.json"):
                path = root / name
                last = read_json(path) if path.is_file() else {}
                if last.get("finished") and last.get("started","") > (started or ""):
                    started, finish = last["started"], last["finished"]
        result["run_elapsed_seconds"] = native_library.recorded_seconds({"started":started,"finished":finish})
        for doc in result["documents"]:
            doc["has_regions"] = _gallery_path(root, doc["doc_id"], doc["pdf_sha256"]).is_file()
            doc["elapsed_seconds"] = _paper_elapsed(root/"documents"/doc["doc_id"],doc["pdf_sha256"],{},
                                                   docs[doc["doc_id"]],observed)
        plan = read_json(root / "queue.json")["documents"]
        by_id = {r["id"]: r for r in plan}
        active_ids = {lane["doc_id"] for lane in active}
        result["active"] = []
        for lane in active:
            if lane["doc_id"] not in by_id:
                continue
            item = _paper_progress(root, by_id[lane["doc_id"]], lane, docs.get(lane["doc_id"]), observed=observed)
            item["preflight"] = bool(lane.get("prefetch") or lane.get("phase")=="crops"
                                     or scheduler.get("stage")=="preflight"
                                     or (selection and lane.get("phase")=="prepare"))
            result["active"].append(item)
        permitted = root / "marked_revisions.json"
        approvals = read_json(permitted) if permitted.is_file() else {}
        result["waiting"] = []
        for row in plan:
            if row["id"] in docs or row["id"] in active_ids:
                continue
            item = _paper_progress(root, row, {},observed=observed)
            if not native_library.eligible(row, approvals):
                item["stage"] = "held"
            result["waiting"].append(item)
    return result


def document_graph(pilot, doc):
    manifest_path = native_library.directory(pilot) / "manifest.json"
    for _ in range(2):
        manifest = read_json(manifest_path)
        item = manifest["documents"].get(doc)
        if not item:
            return None
        slot = {"library": "storage", "gao_adeia": "retained_storage"}[item["index"]]
        storage = pilot / manifest[slot]
        entities = read_json(storage / "kv_store_full_entities.json")[doc]["entity_names"]
        relations = read_json(storage / "kv_store_full_relations.json")[doc]["relation_pairs"]
        if read_json(manifest_path)["generation"] == manifest["generation"]:
            return {"entities": entities, "relations": relations}
    raise ValueError("Index changed")


_SEARCH_LOCK = threading.Lock()
PDF_LOCK = threading.Lock()


def search(pilot, query, limit, *, doc_ids=None):
    with _SEARCH_LOCK:
        return native_library.search(pilot, query, limit, encoder=retrieval_model(), doc_ids=doc_ids)


def source_pages(pilot, hits, *, with_images=True, page_limit=6, with_quote_blocks=True, visual_pages=()):
    pages, images, seen, pdf_bytes = [], {}, set(), {}
    reading_copies = {}
    view = load_effective_evidence(pilot)
    for hit in hits:
        doc = hit["doc_id"]
        if doc not in pdf_bytes:
            path = Path(hit["pdf"]).resolve()
            if not path.is_relative_to((pilot / "collection").resolve()) or not path.is_file():
                continue
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != hit["pdf_sha256"]:
                raise QAError("原 PDF 版本已变更，请更新索引再提问。")
            pdf_bytes[doc] = raw
        with PDF_LOCK, pymupdf.open(stream=pdf_bytes[doc], filetype="pdf") as pdf:
            for n in range(hit["page"], min(hit["page_end"], len(pdf)) + 1):
                if (doc, n) in seen:
                    continue
                seen.add((doc, n))
                page = pdf[n - 1]
                body = page.get_text(sort=True).strip()
                if not body:
                    if doc not in reading_copies:
                        reading_copies[doc] = page_plan(pilot / "parsed" / doc, {"sha256": hit["pdf_sha256"], "pages": len(pdf)})
                    body = reading_copies[doc][n - 1]
                    if not body and (doc, n) not in visual_pages:
                        continue
                source = view.source({"doc_id": doc, "title": hit["title"], "pdf_page": n,
                                      "pdf_sha256": hit["pdf_sha256"], "text": body,
                                      "evidence_id": f"{doc}:page:{n}", "framework_page": True})
                if any(q.get("status") == "stale" for q in source.get(FIELD, [])):
                    continue
                if with_quote_blocks:
                    source["reading_order"] = page.get_text().strip() or body
                    source["quote_blocks"] = text_blocks(page)
                    source["page_transform"] = (tuple(page.rotation_matrix), page.rect.width, page.rect.height)
                pages.append(source)
                if with_images and len(images) < 6:
                    scale = 1400 / max(page.rect.width, page.rect.height)
                    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                    images[doc, n] = base64.b64encode(pix.tobytes("jpeg", jpg_quality=85)).decode("ascii")
                if page_limit is not None and len(pages) == page_limit:
                    return pages, images
    return pages, images


def idea_sources(pilot, focus, count):
    scope = None
    if not focus:
        docs = list(read_json(native_library.directory(pilot) / "manifest.json")["documents"].items())
        if not docs:
            return [], ""
        selected = random.sample(docs, min(count, len(docs)))
        scope = {doc for doc, _ in selected}
        focus = "；".join(row["title"] for _, row in selected)
    hits = search(pilot, focus, 10, doc_ids=scope)["hits"]
    pages, _ = source_pages(pilot, hits, with_images=False, with_quote_blocks=False)
    return pages, focus


_NATIVE_PROMPT = """用中文先回答用户当前的问题。利用检索到的知识图谱和论文片段，区分试验对象、条件、阶段、数值及单位。
即使没有可定位的 PDF 原页，也回答能确定的定义、原理、工程取舍或诊断思路。明确区分框架材料中的陈述和补充的通用知识。
框架图谱若已明确给出对象、数值和条件，即使另附的 PDF 页不含该段，也应按框架材料报告并标注【原页未定位】。
论文特有的数据、图表读数、实验结论或逐字引文只能按实际提供的材料陈述；遇到冲突应说明，不编造数值、作者或来源。
仅输出一个 JSON 对象，包含 answer、answerability（supported、partial 或 insufficient）和 quotes。
只在有对应原页的论断后使用本轮提供的 [S编号]，每个编号在 quotes 中给出该页的 1 至 4 个连续原文短引，每段 4 至 350 字符。保留原文语言。
仅由框架片段支持且没有原页的论断在相关段末写【原页未定位】。补充的通用解释明确写为通用知识。无可用编号时 quotes 返回空对象，不填写页码或借用历史编号。
answerability 按问题的实质内容能回答多少填写；仅缺页码不降低该字段。
优先复制能支持所述事实的最短完整短语或句子，保留数字、单位和实验条件。分散在页内不同位置的依据分别摘录。
框架上下文
{context_data}"""


def _retrieved_crop(pilot, doc, page, sha, digest, with_images):
    path = _gallery_path(native_library.directory(pilot), doc, sha)
    try:
        regions = _indexed_regions(path, sha, path.stat().st_mtime_ns)
        region = next((r for r in regions if r["sha256"] == digest and r["page"] == page and not r["reason"]), None)
        if region is None:
            return None
        image = region_bytes(pilot, doc, digest, sha) if with_images else None
    except (OSError, ValueError):
        return None
    kind, caption = region["kind"], region["caption"]
    labels = numbered_objects.labels(caption, caption=True)
    label = {"image": "图", "table": "表", "equation": "公式"}[kind]
    label += " " + labels[0][1] if labels and labels[0][0] == kind else ""
    grids = numbered_objects.markdown_grids(region["grid_text"]) if kind == "table" else []
    return dict(doc_id=doc, pdf_page=page, kind=kind, label=label, caption=caption, digest=digest,
                image=image, cells=numbered_objects.cell_records(grids))


def _page_supplement(question, system, locators, papers, documents, pilot, with_images, targets=(), comparisons=(),
                     native_sources=None, scoped_doc=None, fill_scoped_pages=True):
    import tiktoken
    from kg_pilot.bilingual_retrieval import plan_query

    # Read only the framework's reference list. Arbitrary strings in a paper
    # cannot add a document to the evidence set.
    if native_sources is None:
        # Older callers supply the native formatted prompt only. Never parse
        # source-looking strings outside its final reference list.
        _, heading, refs = system.rpartition("Reference Document List (")
        native_sources = [dict(location=locators[key], reference=ref, graph=False, crop=None)
                          for ref, key in re.findall(r"^\[(\d+)\] (KGREF\d+)\s*$", refs, re.M)
                          if heading and key in locators]
    hits, ranges = [], []
    for target in targets:
        doc, n = target["doc_id"], target["pdf_page"]
        paper = papers[doc]
        if not any(h["doc_id"] == doc and h["page"] == n for h in hits):
            hits.append(dict(doc_id=doc, pdf_sha256=documents[doc]["sha256"], pdf=paper["local_path"],
                             title=paper["title"], page=n, page_end=n, chunk_id="numbered-object"))
    # Interleave subjects before the model's page-image and text budgets are spent.
    for entries in zip_longest(*(item["pages"] for item in comparisons)):
        for entry in entries:
            if entry:
                doc, n = entry
                hits.append(dict(doc_id=doc, pdf_sha256=documents[doc]["sha256"], pdf=papers[doc]["local_path"],
                                 title=papers[doc]["title"], page=n, page_end=n, chunk_id="comparison"))
    graph_targets = []
    known_crops = {t.get("digest") for t in targets}
    for origin in native_sources:
        doc, start, end, chunk = origin["location"]
        if doc not in documents:
            continue
        paper = papers[doc]
        if paper["sha256"] != documents[doc]["sha256"]:
            raise QAError("目录中的原件版本与已发布索引不一致。")
        path = Path(paper["local_path"])
        if not path.is_absolute() and not path.is_file():
            path = pilot / "collection" / (doc + ".pdf")
        hits.append({"doc_id": doc, "pdf_sha256": paper["sha256"], "pdf": path, "title": paper["title"],
                     "page": start, "page_end": end, "chunk_id": chunk, "graph_source": origin["graph"]})
        ref = origin["reference"]
        ranges.append((ref or "图谱来源", doc, start, end))
        digest = origin["crop"]
        if digest and digest not in known_crops and len(graph_targets) < 3 and start == end:
            crop = _retrieved_crop(pilot, doc, start, paper["sha256"], digest, with_images)
            if crop:
                graph_targets.append(crop)
                known_crops.add(digest)
    supplemental_pages = set()
    if fill_scoped_pages and scoped_doc and native_sources and hits:
        # When native hits already cover at least half of a named paper, give
        # its first missing pages a small share of the existing context budget.
        covered = {n for hit in hits for n in range(hit["page"], hit["page_end"] + 1)}
        missing = sorted(set(range(1, documents[scoped_doc]["pages"] + 1)) - covered)
        if len(missing) <= len(covered):
            origin = hits[0]
            hits.extend(dict(origin, page=n, page_end=n, chunk_id="scoped-paper-page", graph_source=False)
                        for n in missing[:3])
            supplemental_pages.update((scoped_doc, n) for n in missing[:3])
    page_images_needed = not targets or any(not t.get("image") and not t.get("cells") for t in targets)
    visual_pages = {(t["doc_id"], t["pdf_page"]) for t in (*targets, *graph_targets) if t.get("image") or t.get("cells")}
    pages, images = source_pages(pilot, hits, with_images=with_images and page_images_needed, page_limit=None,
                                 visual_pages=visual_pages)
    numbers = {}
    for i, page in enumerate(pages, 1):
        page["id"] = f"S{i}"
        numbers[page["doc_id"], page["pdf_page"]] = page["id"]
    mapping = ["框架片段引用与可核对原页的对应关系"]
    focus_by_page = {}
    for item in comparisons:
        labels = []
        for doc, n in item["pages"]:
            if (doc, n) in numbers:
                labels.append(f"{numbers[doc,n]} {papers[doc]['title']} · PDF {n}")
                focus_by_page.setdefault((doc, n), set()).update(re.findall(r"[a-z0-9-]{3,}", item["lookup"].casefold()))
        mapping.append(f"比较对象 {item['identity']} 的候选原页：" + ("；".join(labels) or "未找到"))
    if comparisons:
        mapping.append("逐个比较对象核对来源并分别引用。确认作者、样品及研究归属；参考文献列表不能证明被引论文的结果。缺少某一侧的实证时请注明并用 partial。")
    for ref, doc, start, end in ranges:
        ids = [numbers[doc, n] for n in range(start, end + 1) if (doc, n) in numbers]
        mapping.append(f"{ref} → {papers[doc]['title']} " + " ".join(ids))
    tokenizer = tiktoken.get_encoding("o200k_base")
    encode = tokenizer.encode_ordinary
    header = "\n".join(mapping)
    budget = max(0, 8000 - len(encode(system + header)) - 70)
    terms = {term.casefold() for c in plan_query(question).concepts for term in c.phrases}
    terms.update(re.findall(r"[a-z0-9][a-z0-9.-]+", question.casefold()))
    supplemental_focus = set()
    if supplemental_pages:
        # A trailing question often asks for conditions omitted by result pages.
        last_question = re.split(r"[?？。]", question.rstrip().rstrip("?？。"))[-1]
        supplemental_focus = {term.casefold() for c in plan_query(last_question).concepts for term in c.phrases}
    excerpts, attachments = [], []
    for index, page in enumerate(pages):
        # Give each returned physical page some room; favor verbatim windows
        # containing the terms of the question. The full page verifies quotes.
        source_id = page["id"]
        text = page["text"]
        windows = [text[i:i + 1500] for i in range(0, len(text), 1100)]
        limits = " ".join(q["usage_limit"] for q in page.get(FIELD, []) if q.get("usage_limit"))
        page_key = (page["doc_id"], page["pdf_page"])
        focus = supplemental_focus if page_key in supplemental_pages else set()
        page_terms = terms | focus | focus_by_page.get(page_key, set())
        best = max(windows, key=lambda w: (sum(t in w.casefold() for t in focus),
                                           sum(t in w.casefold() for t in page_terms)), default="")
        excerpt = tokenizer.decode(encode(f"[{source_id}] {limits}\n{best}")[:budget // (len(pages) - index)])
        excerpts.append(excerpt)
        budget -= len(encode(excerpt))
        img = images.get((page["doc_id"], page["pdf_page"]))
        if img and not targets and (page["doc_id"], page["pdf_page"]) not in visual_pages and len(attachments) < 2 * (6 - len(graph_targets)):
            attachments.extend([{"type": "text", "text": f"[{source_id}] {page['title']}"},
                                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + img}}])
    by_page = {(p["doc_id"],p["pdf_page"]):p for p in pages}
    extras = []
    for t in (*targets, *graph_targets):
        original = by_page.get((t["doc_id"], t["pdf_page"]))
        if not original:
            continue
        sid = f"S{len(pages)+1}"
        visual = {k:t[k] for k in ("label","kind","caption","digest") if k in t}
        source = dict(original, id=sid, visual=visual, cells=t.get("cells", {}))
        # Send only cells actually offered to the model; the backend builds the
        # selected cell from local values rather than accepting returned coordinates.
        lines = []
        cell_budget = 6000
        offered = {}
        for cell_id, cell in source["cells"].items():
            entry = f"{cell_id} {cell['row_label']} | {cell['column']} | {cell['value']}"
            if len(entry) > cell_budget:
                break
            offered[cell_id] = cell
            lines.append(entry)
            cell_budget -= len(entry)
        source["cells"] = offered
        full_page = images.get((t["doc_id"], t["pdf_page"])) if not t.get("image") else None
        visual["image_sent"] = bool(with_images and len(attachments) < 12 and (t.get("image") or full_page))
        pages.append(source)
        extras.append(f"[{sid}] {original['title']} · {t['label']} · {t['caption']}\n" + "\n".join(lines))
        if visual["image_sent"]:
            visual["image_kind"] = "crop" if t.get("image") else "page"
            url = ("data:image/jpeg;base64," + full_page) if full_page else (
                "data:image/png;base64," + base64.b64encode(t["image"]).decode())
            attachments.extend([{"type":"text", "text":f"[{sid}] {t['label']} · {t['caption']}"},
                                {"type":"image_url","image_url":{"url":url}}])
    if extras:
        excerpts.extend(["以下编号直接对应图或表，回答其读数时使用该编号。图中估读值注明约数。"
                         "未收到图片时只能使用给出的图注、原文和单元格，勿猜测图中数值。"
                         "图表编号允许省略逐字短引。引用表内数值时在 JSON 的 cells 对象中按来源编号列出对应的单元格 ID，"
                         '例如 "cells":{"S8":["G1R2C3"]}。', *extras])
    return pages, header + "\n" + "\n".join(excerpts), attachments, hits


def _quote_map(quotes, cited_ids=()):
    if not isinstance(quotes, list):
        return quotes
    grouped = {}
    for item in quotes:
        if isinstance(item, str):
            labelled = re.fullmatch(r"\s*\[(S\d+)\]\s*[:：]\s*(.+)", item, re.S)
            if labelled:
                key, value = labelled.groups()
            elif len(cited_ids) == 1:
                key, value = next(iter(cited_ids)), item
            else:
                continue
        elif not isinstance(item, dict):
            continue
        elif len(item) == 1:
            key, value = next(iter(item.items()))
        else:
            key, value = item.get("source", item.get("reference_id", item.get("id"))), item.get("text")
        if not isinstance(key, str):
            continue
        grouped.setdefault(key, []).extend(value if isinstance(value, list) else [value])
    return grouped


def _completion(status, connection, key, messages, stage, trace):
    payload = {"model": status["model"], "messages": messages, "stream": False}
    if connection.get("provider_id") == "paratera" and "v4" in status["model"].lower():
        payload.update(temperature=0, max_tokens=4096, thinking={"type": "disabled"},
                       response_format={"type": "json_object"})
    raw = qa.generate_completion(connection, key, payload)
    choice = raw["choices"][0]
    if trace is not None:
        trace.setdefault("calls", []).append({"stage": stage, "messages": messages,
            "usage": raw.get("usage"), "raw": choice["message"]["content"]})
    if choice.get("finish_reason") == "length":
        raise QAError("模型回答已被截断。")
    return choice["message"]["content"]


def verified_answer(content, sources, question, status, connection, key, trace=None, *, suggest_title=False, bind_names=True, region_sources=(), supplemental_sources=()):
    if bind_names and any(s.get("visual") for s in sources):
        try:
            raw = json.loads(re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", content.strip().lstrip("\ufeff").strip(), flags=re.I))
        except ValueError:
            raw = None
        if isinstance(raw, dict) and isinstance(raw.get("answer"), str):
            raw["answer"] = numbered_objects.link_named_objects(raw["answer"], sources)
            content = json.dumps(raw, ensure_ascii=False)
    validated = validate_answer(content, sources, allow_unknown_citations=True, include_title=suggest_title)
    answer = validated["answer"] = MANUAL_PAGE.sub(lambda m: m[0] + "【页码未经核验】", validated["answer"])
    body = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip().lstrip("\ufeff").strip(), flags=re.I))
    used = dict.fromkeys(re.findall(r"\[(S\d+)\]", answer))
    used.update(dict.fromkeys(supplemental_sources))
    quotes = _quote_map(body.get("quotes"), used)
    checks = {p["id"]: check_spans(quotes.get(p["id"]) if isinstance(quotes, dict) else None, p)
              for p in sources if p["id"] in used}
    failed = [p for p in sources if p["id"] in checks and p["id"] not in region_sources and not (p.get("visual") and not checks[p["id"]]) and
              (not checks[p["id"]] or not all(s["matched"] for s in checks[p["id"]]))]
    if failed:
        import tiktoken
        encoder = tiktoken.get_encoding("o200k_base")
        pages = []
        for p in failed:
            spans = checks[p["id"]]
            page = {"id": p["id"], "text": encoder.decode(encoder.encode_ordinary(p["text"])[:7800 // len(failed)])}
            if spans:
                page["unmatched_slots"] = {str(i): span["text"] for i, span in enumerate(spans, 1) if not span["matched"]}
            pages.append(page)
        messages = [{"role": "system", "content":
            '为已有回答核对引文。只输出 JSON，例如 {"quotes":{"S1":["verbatim text"]}}。'
            '带 unmatched_slots 的来源只修列出的槽位，返回 {"quotes":{"S1":{"2":"替换第2段的连续原文"}}}；'
            '无法为该槽位的陈述找到依据时留空。'
            '对每个编号，找出该物理页中直接支持对应陈述的1至4条连续原文，每条4至350字符。'
            '表格可分成几条连续短引。该页不能支持陈述就返回空数组。不得改写答案、替换页码或拼接原文。'},
            {"role": "user", "content": json.dumps({"question": question, "answer": answer,
                                                    "pages": pages}, ensure_ascii=False)}]
        try:
            corrected = _completion(status, connection, key, messages, "quote_check", trace)
            quotes = _quote_map(json.loads(corrected)["quotes"], [p["id"] for p in failed])
        except (QAError, KeyError, IndexError, TypeError, ValueError):
            # The optional repair cannot invalidate a match from the first pass.
            quotes = {}
        for p in failed:
            sid = p["id"]
            checks[sid] = merge_repair(checks[sid], quotes.get(sid) if isinstance(quotes, dict) else None, p)

    cited, issues = [], []
    for source in sources:
        sid = source["id"]
        if sid not in checks:
            continue
        spans = checks[sid]
        ref = {k: source[k] for k in ("id", "title", "doc_id", "pdf_page", "pdf_sha256")}
        ref["quote_checks"] = spans
        matched = [s["text"] for s in spans if s["matched"]]
        if source.get("visual"):
            vis = dict(source["visual"])
            ids = body.get("cells", {})
            picked = ids.get(sid, []) if isinstance(ids, dict) else []
            picked = [picked] if isinstance(picked, str) else picked
            ids_valid = isinstance(picked, list) and all(isinstance(k,str) and k in source["cells"] for k in picked)
            vis["cells"] = [dict(source["cells"][k], id=k) for k in dict.fromkeys(
                k for k in (picked if isinstance(picked,list) else []) if isinstance(k,str) and k in source["cells"])]
            if not ids_valid:
                vis["cell_warning"] = "有单元格编号未匹配到此表。"
            elif source["cells"] and not vis["cells"]:
                vis["cell_warning"] = "本次回答只定位到表格，未指定单元格。"
            for cell in vis["cells"]:
                box = cell.pop("pdf_bbox", None)
                if box and source.get("page_transform"):
                    matrix,w,h = source["page_transform"]
                    rect = (pymupdf.Rect(box) * pymupdf.Matrix(*matrix)) & pymupdf.Rect(0,0,w,h)
                    if not rect.is_empty:
                        cell["box"] = [v/size for v,size in zip(rect,(w,h,w,h))]
            ref["visual"] = vis
            if matched:
                ref["verified_quote"] = "\n…\n".join(matched)
            if len(matched) < len(spans):
                ref["quote_issue"] = "partial_quote" if matched else "unmatched_quote"
            cited.append(ref)
            continue
        if sid in region_sources:
            ref["page_region"] = True
        if matched or sid in region_sources:
            ref["verified_quote"] = "\n…\n".join(matched)
            if len(matched) < len(spans):
                ref["quote_issue"] = "partial_quote"
            cited.append(ref)
        else:
            issues.append({**ref, "quote_issue": "unmatched_quote"})
    known_ids = {s["id"] for s in sources}
    issues.extend({"id": sid, "quote_issue": "unknown_source"}
                  for sid in used if sid not in known_ids)
    return {**validated, "sources": cited, "citation_issues": issues}


def _claim_markers(body, claims, links, issues, pages):
    by_claim = {}
    for link in links:
        by_claim.setdefault(link["n"], {})[link["id"]] = None
    missing = {issue.get("n") for issue in issues}
    text = body
    pending = {}
    unresolved = 0
    unlinked = []
    for claim in reversed(claims):
        n = claim["n"]
        if n in by_claim:
            labels = "".join(f"[{sid}]" for sid in by_claim[n])
        elif claim["hints"]:
            labels = "".join(f"【候选:{sid}】" for sid in claim["hints"])
            for sid in claim["hints"]:
                source = pages[sid]
                pending[sid] = {key:source[key] for key in
                                ("id", "title", "doc_id", "pdf_page", "pdf_sha256", "visual") if key in source}
            unresolved += 1
        elif n in missing:
            labels = "【此处引文未核验】"
            unresolved += 1
        else:
            unlinked.append(body[claim["start"]:claim["end"]])
            continue
        offset = claim["end"]
        text = text[:offset] + labels + text[offset:]
    return text, list(pending.values()), unresolved, list(reversed(unlinked))


def _audit_body(pilot, question, content, all_claims, invalid, by_id, evidence, documents, papers,
               response, status, connection, key, trace=None, *, focus=None, with_images=True):
    from web import answer_depth, citation_review
    claims = focus if focus is not None else all_claims
    audit = citation_review.review(pilot, question, content, claims, by_id, evidence, documents, papers,
        lambda msgs, stage: _completion(status, connection, key, msgs, stage, trace),
        core_only=focus is not None, with_images=with_images)
    links, rejected = audit["links"], audit["rejected"]
    sources = list(by_id.values())
    response["retrieval"]["pages"] = len({(p["doc_id"],p["pdf_page"]) for p in sources})
    response["retrieval"]["added_pages"] = audit["added"]
    response["warnings"].extend(audit["warnings"])
    quotes, cells = {}, {}
    for link in links:
        sid = link["id"]
        if link.get("quote"):
            quotes.setdefault(sid, []).append(link["quote"])
        if link.get("cell"):
            cells.setdefault(sid, []).append(link["cell"])
    display, pending, unresolved, unlinked = _claim_markers(content, claims, [l for l in links if not l.get("supplement")], invalid + rejected, by_id)
    formatted = json.dumps(dict(answer=display, quotes=quotes, cells=cells), ensure_ascii=False)
    regions = {l["id"] for l in links if l.get("region", {}).get("kind") == "page"}
    verified = verified_answer(formatted, sources, question, status, connection, key, trace,
                               bind_names=False, region_sources=regions,
                               supplemental_sources={l["id"] for l in links if l.get("supplement")})
    guidance = [{"text":content[all_claims[t["n"]-1]["start"]:all_claims[t["n"]-1]["end"]], **t} for t in audit["advice"]]
    # Original page references outside the focused audit stay clickable.
    focused = {c["n"] for c in claims}
    outside = [c for c in all_claims if c["n"] not in focused and c["hints"]]
    if outside:
        outside_links = [dict(n=c["n"],id=sid,start=c["start"],end=c["end"],page_reference=True)
                         for c in outside for sid in c["hints"]]
        full_display, pending, unresolved, unlinked = _claim_markers(content, all_claims,
            [l for l in links if not l.get("supplement")] + outside_links, invalid+rejected, by_id)
        verified["answer"] = full_display
        existing = {r["id"] for r in verified["sources"]}
        verified["sources"].extend(dict(answer_depth.locator(by_id[sid]), page_reference=True)
            for sid in dict.fromkeys(l["id"] for l in outside_links) if sid not in existing)
        links = links + outside_links
    verified.update(original_answer=content, citation_links=links, citation_candidates=pending,
                    unlinked_passages=unlinked, engineering_advice=guidance)
    if unresolved:
        response["warnings"].append(f"有 {unresolved} 处陈述的候选引用未通过原页核对。")
    elif invalid or rejected:
        response["warnings"].append("已略去未匹配的候选引用。")
    return {**response, **verified}


def answer(pilot, question, history, *, channel="subscription", allowed_docs=None, index_pilot=None, trace=None,
           model=None, suggest_title=False, suggest_questions=False, on_body=None):
    from web import anchored_citations, answer_depth, citation_review
    from kg_pilot.native_query import QUERY_ENGINE, reader
    from lightrag.prompt import PROMPTS

    status, connection, key = qa.generation_settings(channel, model) if model else qa.generation_settings(channel)
    history = normalize_history(history)
    allowed = _requested_papers(question)
    if allowed is not None:
        history = []
    index_pilot = index_pilot or pilot
    manifest = read_json(native_library.directory(index_pilot) / "manifest.json")
    documents = {doc: row for doc, row in manifest["documents"].items()
                 if (allowed is None or doc in allowed) and (allowed_docs is None or doc in allowed_docs)}
    papers = {r["doc_id"]: r for r in read_json(pilot / "catalog/papers.json")}
    if on_body:
        documents = anchored_citations.expansion_scope(question,documents)
    query = qa.follow_up_query(question, history, connection, key, status["model"]) if documents else question
    if trace is not None:
        trace["retrieval_query"] = query
    comparisons = []
    compare = cross_paper.comparison_candidate(query, (), len(documents))
    if compare:
        messages = [{"role": "system", "content": cross_paper.PLAN_INSTRUCTION}, {"role": "user", "content": query}]
        facets = cross_paper.subjects(_completion(status, connection, key, messages, "comparison_plan", trace))
        if facets:
            comparisons = cross_paper.evidence(index_pilot, manifest, documents, papers, facets)
            if trace is not None:
                trace["comparison_subjects"] = comparisons
    targets = numbered_targets(pilot, query, papers, documents)
    scoped_doc = None
    if not comparisons and not cross_paper._MULTI.search(query) and allowed is None and not re.search(r"跨文献|其他研究|其他论文|other (?:papers|studies)", question, re.I):
        from kg_pilot.bilingual_retrieval import plan_query
        plan = plan_query(question, {d:papers[d] for d in documents if d in papers})
        if len(plan.title_docs) == 1:
            scoped_doc, = plan.title_docs
            documents = {d:documents[d] for d in plan.title_docs}
            targets = [t for t in targets if t["doc_id"] in documents]
    sources = []
    evidence_for_links = None
    failure = []
    response = {"provider": status["provider"], "model": status["model"], "warnings": [], "sources": [],
                "retrieval": {"mode": "native", "engine": QUERY_ENGINE, "pages": 0,
                              "generation": manifest["generation"]}}

    def complete(prompt, system, previous, locators, *, framework_context=True, native_sources=None):
        nonlocal evidence_for_links
        try:
            attachments = []
            if system:
                pages, supplement, attachments, hits = _page_supplement(
                    query, system, locators, papers, documents, pilot, channel == "subscription", targets, comparisons,
                    native_sources=native_sources, scoped_doc=scoped_doc, fill_scoped_pages=not on_body)
                if compare and len(documents)>=2:
                    from web import study_evidence
                    more, detail, checked = study_evidence.supplement(pilot,query,pages,papers,documents,
                        lambda messages:_completion(status,connection,key,messages,"study_evidence",trace))
                    response["retrieval"]["study_evidence"] = checked
                    if detail:
                        supplement += "\n" + detail
                        pages.extend(more)
                        hits.extend(dict(doc_id=p["doc_id"],page=p["pdf_page"],page_end=p["pdf_page"],
                                         chunk_id="study-evidence") for p in more)
                sources[:] = pages
                response["retrieval"]["pages"] = len({(p["doc_id"],p["pdf_page"]) for p in pages})
                if trace is not None:
                    trace.update(hits=[{k: v for k, v in h.items() if k != "pdf"} for h in hits],
                                 pages=[(p["id"], p["doc_id"], p["pdf_page"]) for p in pages])
                    trace["visuals"] = [{**p["visual"],"id":p["id"],"doc_id":p["doc_id"],"page":p["pdf_page"]}
                                        for p in pages if p.get("visual")]
                basis = "original_pages" if pages else "framework_context" if framework_context else "general_knowledge"
                response["retrieval"]["answer_basis"] = basis
                if not pages:
                    supplement = ("本轮没有可引用的物理页编号。请根据所提供的框架上下文作答，标明未定位的部分。"
                                  if framework_context else "本轮在限定范围内没有取得可用于回答的检索材料。"
                                  "可回答通用原理并说明具体研究的哪些信息无法确认。不要暗示答案来自某篇论文。")
                prompt = question + "\n\n" + supplement
            messages = ([{"role": "system", "content": system}] if system else []) + previous
            messages.append({"role": "user", "content": [{"type": "text", "text": prompt}, *attachments]
                             if attachments else prompt})
            if on_body and system:
                messages = anchored_citations.body_messages(messages, previous)
                messages[0]["content"] = answer_depth.FORMAT + "\n" + messages[0]["content"].replace("只写正文和这些编号","answer 字段只写正文和这些编号")
                evidence_for_links = messages[-1]["content"]
            if suggest_questions and system:
                messages[0]["content"] += qa.SUGGESTED_QUESTIONS_INSTRUCTION
            if not system:
                provider = [connection.get("provider_id"), connection.get("base_url"), status["model"],
                            connection.get("effort", status.get("effort"))]
                result, hit = native_query_cache.keywords(pilot, provider, messages,
                    lambda: _completion(status, connection, key, messages, "keywords", trace))
                if trace is not None:
                    trace["keyword_cache_hit"] = hit
                return result
            return _completion(status, connection, key, messages, "answer", trace)
        except Exception as exc:
            failure.append(exc)
            raise

    instruction = _NATIVE_PROMPT
    if history:
        instruction += "\n\n" + qa.CURRENT_QUESTION_RULE
    if suggest_title and not on_body:
        instruction += qa.TITLE_INSTRUCTION
    content = reader.query(index_pilot, manifest, documents, query, history, complete, instruction) if documents else PROMPTS["fail_response"]
    if failure:
        raise failure[0]
    if content == PROMPTS["fail_response"]:
        content = complete(question, instruction.replace("{context_data}", "框架未返回上下文。"), history, {},
                           framework_context=False)
    if not isinstance(content, str) or not content.strip():
        raise QAError("框架原生查询未返回答案，请检查索引与生成服务。")
    if suggest_questions:
        response["suggested_questions"] = qa.suggested_questions(content, question, history)
    if on_body:
        by_id = {p["id"]: p for p in sources}
        draft, kind, key_points, title = answer_depth.unpack(content, question, query, bool(comparisons))
        content, claims, invalid = anchored_citations.parse_draft(draft, by_id)
        response["retrieval"].update(citation_mode="page_references",question_type=kind,
                                     review_status="basic" if kind=="general" else "checking")
        if suggest_title and isinstance(title,str) and title.strip():
            response["title"]=title.strip()[:64]
        for sid,(image_kind,_) in citation_review.source_images(evidence_for_links,by_id).items():
            by_id[sid]["image_kind"] = image_kind
        context = dict(draft=draft,pages=[answer_depth.locator(p) for p in sources])
        scope = anchored_citations.expansion_scope(question,documents)
        if set(scope)!=set(manifest["documents"]):
            context["scope"] = list(scope)
        preview = {**response, **answer_depth.page_answer(content,claims,by_id), "review_context":context}
        if invalid:
            preview["warnings"]=["已略去未对应本轮原页的来源编号。"]
        if not sources:
            preview["warnings"]=["本轮正文尚无可回查的 PDF 原页。"]
        on_body({**preview,"retrieval":dict(preview["retrieval"])})
        if kind=="general":
            return preview
        response={**response, "retrieval":dict(response["retrieval"]), "review_context":context}
        try:
            verified = _audit_body(pilot, question, content, claims, invalid, by_id, evidence_for_links, scope,
                papers,response,status,connection,key,trace,focus=answer_depth.core_claims(content,claims,key_points),
                with_images=channel=="subscription")
            response["retrieval"]["review_status"]="auto"
            verified["review_context"]={**context, "pages":[answer_depth.locator(p) for p in by_id.values()]}
        except Exception:
            return {**preview, "retrieval":{**preview["retrieval"],"review_status":"incomplete"},
                    "warnings":["自动核验未完成，可查看已定位的原页或再次深度核验。"]}
    else:
        verified = verified_answer(content, sources, question, status, connection, key, trace, suggest_title=suggest_title)
    basis = response["retrieval"].get("answer_basis")
    if basis == "framework_context":
        response["warnings"].append("本轮提供了框架检索上下文，引用尚未定位到 PDF 原页。")
    elif basis == "general_knowledge":
        response["warnings"].append("本轮没有检索到可用材料，回答中的通用解释未经本库文献核对。")
    elif not verified["sources"] and not verified["citation_issues"]:
        response["warnings"].append("本轮找到了候选原页，回答未给出可核验的原文引用。")
    if comparisons and not cross_paper.covers_subjects(comparisons, verified["sources"]):
        response["warnings"].append("未能把已核验的原页引用分别对应到每个比较对象，请检查各项来源。")
    return {**response, **verified}


class ReviewSourceError(ValueError):
    """The saved page pointers cannot be resolved against the published corpus."""


def review_existing(pilot, question, draft, locators, *, scope, channel, model):
    """Reopen the cited physical pages and audit the saved draft, without answering again."""
    from web import anchored_citations, answer_depth, citation_review
    from kg_pilot.native_query import QUERY_ENGINE
    manifest = read_json(native_library.directory(pilot)/"manifest.json")
    papers = {p["doc_id"]:p for p in read_json(pilot/"catalog/papers.json")}
    requested = _requested_papers(question)
    documents = {d:r for d,r in manifest["documents"].items() if
                 (scope is None or d in scope) and (requested is None or d in requested)}
    documents = anchored_citations.expansion_scope(question,documents)
    hits=[]
    for ref in locators:
        doc,n=ref["doc_id"],ref["pdf_page"]
        record=documents.get(doc)
        if not record or doc not in papers or not 1<=n<=record["pages"]:
            raise ReviewSourceError("原答引用的文献或原页已不在本轮文献范围内。")
        if ref.get("pdf_sha256") and ref["pdf_sha256"]!=record["sha256"]:
            raise ReviewSourceError("原答引用的 PDF 已更换版本，无法按原版本核验。")
        hits.append(dict(doc_id=doc,title=papers[doc]["title"],pdf=papers[doc]["local_path"],
                         pdf_sha256=record["sha256"],page=n,page_end=n))
    keys={(h["doc_id"],h["page"]) for h in hits}
    pages,_=source_pages(pilot,hits,with_images=False,page_limit=None,visual_pages=keys)
    lookup={(p["doc_id"],p["pdf_page"]):p for p in pages}
    by_id,attachments={},[]
    for ref in locators:
        doc,n,sid=ref["doc_id"],ref["pdf_page"],ref["id"]
        if (doc,n) not in lookup or sid in by_id:
            raise ReviewSourceError("原答的页码记录不完整或来源编号重复。")
        p=by_id[sid]=dict(lookup[doc,n],id=sid)
        vis=ref.get("visual") or {}
        crop_sent=False
        if vis.get("label") or vis.get("digest"):
            targets=numbered_targets(pilot,vis.get("label",""),papers,{doc:documents[doc]})
            target=next((t for t in targets if t["pdf_page"]==n and
                         (not vis.get("digest") or t.get("digest")==vis["digest"])),None)
            if not target and vis.get("digest"):
                target=_retrieved_crop(pilot,doc,n,documents[doc]["sha256"],vis["digest"],channel=="subscription")
            if target:
                p["cells"]=target.get("cells",{})
                p["visual"]={k:target[k] for k in ("kind","label","caption","digest") if k in target}
                if channel=="subscription" and target.get("image"):
                    crop_sent = True
                    p["image_kind"]="crop"
                    p["visual"].update(image_kind="crop",image_sent=True)
                    attachments.extend([dict(type="text",text=f"[{sid}] {target['label']}"),
                        dict(type="image_url",image_url=dict(url="data:image/png;base64,"+
                             base64.b64encode(target["image"]).decode()))])
        if not crop_sent and ref.get("image_kind") and channel=="subscription":
            _,img=citation_review.render_page(lambda d:citation_review.open_original(pilot,d,papers,documents),p)
            p["image_kind"]="page"
            if p.get("visual"):
                p["visual"].update(image_kind="page",image_sent=True)
            attachments.extend([dict(type="text",text=f"[{sid}] PDF 第 {n} 页"), img])
    content,claims,invalid=anchored_citations.parse_draft(draft,by_id)
    status,connection,key=qa.generation_settings(channel,model)
    response=dict(model=status["model"],provider=status["provider"],warnings=[],retrieval=dict(
        mode="native",engine=QUERY_ENGINE,generation=manifest["generation"],citation_mode="claim_hints",
        review_status="deep",answer_basis="original_pages" if pages else "framework_context"))
    result=_audit_body(pilot,question,content,claims,invalid,by_id,attachments,documents,papers,response,
                       status,connection,key,with_images=channel=="subscription")
    if result["retrieval"]["pages"]:
        result["retrieval"]["answer_basis"]="original_pages"
    result["review_context"] = dict(draft=draft,pages=[answer_depth.locator(p) for p in by_id.values()])
    if scope is not None or set(documents) != set(manifest["documents"]):
        result["review_context"]["scope"] = list(documents)
    if any(not ref.get("pdf_sha256") for ref in locators):
        result["warnings"].append("旧引用缺少 PDF 版本记录，本次按当前已发布原件核验。")
    return result
