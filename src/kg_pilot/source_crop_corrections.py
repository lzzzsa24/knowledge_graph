"""Apply source-checked crop corrections to an exact PDF and crop revision."""
import asyncio
from functools import lru_cache
import hashlib
import json
from pathlib import Path

import pymupdf as fitz

from kg_pilot.crop_audit import review_page
from kg_pilot.crop_geometry import label_key, overlaps
from kg_pilot.crop_repair import _materialize, _new_box
from kg_pilot.crop_sources import store_bytes
from kg_pilot.native_library import file_hash, read_json


REGISTRY = Path(__file__).with_name("reviewed_crop_corrections.json")


@lru_cache(maxsize=2)
def _plans(path, modified):
    return read_json(path)


def pending_source_correction(audit):
    if audit.get("status") != "needs_review":
        return None
    operations = _plans(REGISTRY, REGISTRY.stat().st_mtime_ns).get(audit.get("revision"))
    if not operations:
        return None
    digest = hashlib.sha256(json.dumps(operations, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if digest in audit.get("source_correction_attempts", {}):
        return None
    return digest, operations


def _page(pdf, number):
    if type(number) is not int or not 1 <= number <= len(pdf):
        raise ValueError("修订记录的 PDF 页号无效")
    return pdf[number - 1]


def _exact_crop(job, items, number, kind, sha, source_box=None):
    matching = [i for i in items if i["page_idx"] == number - 1 and i["type"] == kind
                and i["image_sha256"] == sha and not i.get("filter_reason")
                and (source_box is None or i.get("source_bbox") == source_box)]
    if len(matching) != 1 or file_hash(job.joinpath(matching[0]["img_path"])) != sha:
        raise ValueError("待修复裁图与核实版本不一致")
    return matching[0]


def _source_caption(page, boxes, kind, operation):
    clips = [(_new_box(page, coords) + (-3, -3, 3, 3)) & page.rect for coords in boxes]
    if not clips:
        raise ValueError("原页图注缺少可复验的位置")
    if "visible_caption" in operation:
        caption = operation["visible_caption"].strip()
        if not caption:
            raise ValueError("原页图注可见转写为空")
        return caption, [list(clip) for clip in clips]
    lines = [line.strip() for clip in clips for line in page.get_text("text", clip=clip, sort=True).splitlines()
             if line.strip()]
    text = " ".join(" ".join(lines).split())
    prefix = operation.get("caption_prefix")
    if prefix:
        matches = text.startswith(prefix)
    else:
        key = tuple(operation["label"])
        matches = key[0] == kind and label_key(text) == key
    if not matches or any(label_key(line) for line in lines[1:]):
        raise ValueError("原页图注未能唯一对应到核实的编号或标题")
    return text, [list(clip) for clip in clips]


def _add_table(page, job, items, operation):
    number = operation["page"]
    box = _new_box(page, operation["box"])
    fragment = _exact_crop(job, items, number, "equation", operation["included_sha256"])
    if not box.contains(fitz.Rect(fragment["source_bbox"])):
        raise ValueError("新裁表格未完整覆盖已提取的表内公式")
    caption, boxes = _source_caption(page, operation["caption_boxes"], "table", operation)
    table = {"type":"table", "page_idx":number - 1, "table_caption":[caption], "caption_page_idx":number - 1,
             "caption_bboxes":boxes, "caption_source":"verified_pdf_crop"}
    items.append(_materialize(page, job, table, box))
    fragment["filter_reason"] = "该公式完整保留在核实的整表裁图中"
    return {number}, operation


def _source_image_png(pixmap, mask):
    if pixmap.colorspace and pixmap.colorspace.n > 3:
        pixmap = fitz.Pixmap(fitz.csRGB, pixmap)
    if mask:
        if pixmap.alpha:
            pixmap = fitz.Pixmap(pixmap, 0)
        pixmap = fitz.Pixmap(pixmap, mask)
    return pixmap.tobytes("png")


def embedded_image_png(pdf, xref):
    image = pdf.extract_image(xref)
    if not image:
        raise ValueError("核实的 PDF 嵌入图像不存在")
    mask = fitz.Pixmap(pdf, image["smask"]) if image["smask"] else None
    return _source_image_png(fitz.Pixmap(pdf, xref), mask)


def inline_image_png(page, bbox):
    blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_IMAGES, clip=fitz.INFINITE_RECT())["blocks"]
    matches = [block for block in blocks if block["type"] == 1 and list(block["bbox"]) == bbox]
    if len(matches) != 1:
        raise ValueError("原页未找到唯一匹配的内联图像")
    image = matches[0]
    mask = fitz.Pixmap(image["mask"]) if image.get("mask") else None
    return _source_image_png(fitz.Pixmap(image["image"]), mask)


def _add_embedded_image(page, job, items, operation):
    xref = operation["xref"]
    bbox = operation["embedded_pdf_bbox"]
    placements = [i for i in page.get_image_info(xrefs=True) if i["xref"] == xref and list(i["bbox"]) == bbox]
    visible_bbox = fitz.Rect(bbox) & page.rect
    if type(xref) is not int or xref < 0 or len(placements) != 1 or visible_bbox.is_empty:
        raise ValueError("原页未找到唯一匹配的嵌入图像")
    png = embedded_image_png(page.parent, xref) if xref else inline_image_png(page, bbox)
    digest = hashlib.sha256(png).hexdigest()
    if digest != operation["embedded_sha256"]:
        raise ValueError("原 PDF 图像对象的内容与复核版本不匹配")
    path = job / "original-regions" / f"p{page.number + 1:03}-{digest}.png"
    store_bytes(path, png)
    item = {"type":"image","page_idx":page.number,"source_bbox":list(visible_bbox),"embedded_xref":xref,
            "image_sha256":digest,"img_path":str(path.resolve()),"preview_source":"verified_pdf_image_object"}
    if operation.get("caption_boxes"):
        caption, bounds = _source_caption(page, operation["caption_boxes"], "image", operation)
        item.update(image_caption=[caption],caption_bboxes=bounds,caption_page_idx=page.number,
                    caption_source="verified_pdf_crop")
    items.append(item)
    return {page.number + 1}, operation


def _apply(pdf, job, items, operation):
    number, action = operation["page"], operation["action"]
    page = _page(pdf, number)
    if action in {"confirm_existing", "add_image", "add_equation", "add_embedded_image"}:
        existing = [i for i in items if i["page_idx"] == number - 1 and not i.get("filter_reason")]
        hashes = sorted(file_hash(job.joinpath(i["img_path"])) for i in existing)
        if hashes != sorted(operation["retained_sha256"]):
            raise ValueError("仍在使用的页面裁图与核实版本不一致")
    if action == "confirm_existing":
        return {number}, operation
    if action == "add_embedded_image":
        return _add_embedded_image(page, job, items, operation)
    if action in {"add_image", "add_equation"}:
        box = _new_box(page, operation["box"])
        if any(overlaps(box, i["source_bbox"]) > .88 for i in existing if i.get("source_bbox")):
            raise ValueError("新增裁图与已有证据高度重叠")
        kind = action.removeprefix("add_")
        addition = {"type":kind,"page_idx":number - 1}
        if operation.get("caption_boxes"):
            caption, bounds = _source_caption(page, operation["caption_boxes"], kind, operation)
            addition.update({kind + "_caption":[caption],"caption_bboxes":bounds,
                             "caption_page_idx":number - 1,"caption_source":"verified_pdf_crop"})
        _materialize(page, job, addition, box)["preview_source"] = "verified_pdf_crop"
        items.append(addition)
        return {number}, operation
    if action == "add_table":
        return _add_table(page, job, items, operation)
    item = _exact_crop(job, items, number, operation["kind"], operation["sha256"], operation.get("target_pdf_bbox"))
    field = item["type"] + "_caption"
    footnote_field = item["type"] + "_footnote"
    notes = item.get(footnote_field, [])
    if (action == "exclude" and item.get(field, []) == operation.get("excluded_caption", [])
            and (not notes or notes == operation.get("excluded_footnote") and
                 any(i is not item and i["page_idx"] == number - 1 and not i.get("filter_reason")
                     and all(note in i.get(footnote_field, []) for note in notes) for i in items))):
        item["filter_reason"] = operation["detail"]
        return {number}, {**operation, "excluded_pdf_bbox":item.get("source_bbox")}
    if action == "remove_caption" and item.get(field) == operation["previous_caption"]:
        for attr in (field, "caption_page_idx", "caption_bbox", "caption_bboxes", "caption_source", "caption_continuation"):
            item.pop(attr, None)
        return {number}, operation
    if action == "bind_footnote" and item["type"] in {"image", "table"}:
        note, boxes = _source_caption(page, operation["note_boxes"], item["type"], operation)
        item.update({footnote_field:list(dict.fromkeys([*notes, note])),
                     "footnote_bboxes":boxes,"footnote_source":"verified_pdf_crop"})
        return {number}, operation
    if (action == "split_image" and item["type"] == "image"
            and item.get(field, []) == operation.get("previous_caption", []) and not item.get("image_footnote")):
        details = operation.get("parts") or [{"box":box} for box in operation["boxes"]]
        parts = [_new_box(page, part["box"]) for part in details]
        original = fitz.Rect(item["source_bbox"])
        if len(parts) < 2 or any(overlaps(part, original) < (.7 if detail.get("recover_missing") else .9)
                                 for part, detail in zip(parts, details)):
            raise ValueError("拆分位置与核实的合并裁框不一致")
        for box, part in zip(parts, details):
            kind = part.get("kind", "image")
            result = {"type":kind, "page_idx":number - 1}
            if part.get("caption_boxes"):
                caption, caption_boxes = _source_caption(page, part["caption_boxes"], kind, part)
                result.update({kind + "_caption":[caption], "caption_page_idx":number - 1,
                               "caption_bboxes":caption_boxes,
                               "caption_source":"shared_panel" if part.get("shared_panel") else "verified_pdf_crop"})
            _materialize(page, job, result, box)
            result["preview_source"] = "verified_pdf_crop"
            items.append(result)
        item["filter_reason"] = "合并预览已按原页分成独立技术图"
        return {number}, operation
    if action == "recrop_" + item["type"] and item["type"] in {"image", "table", "equation"}:
        box = _new_box(page, operation["box"])
        included = [_exact_crop(job, items, number, item["type"], sha) for sha in operation.get("included_sha256", [])]
        if any(i is item or not box.contains(fitz.Rect(i["source_bbox"])) or i.get(i["type"] + "_footnote") or
               (i.get(field) and not operation.get("preserve_printed_panel_captions")) for i in included):
            raise ValueError("组合裁图须完整覆盖子图与相关技术说明")
        old_box = fitz.Rect(item["source_bbox"])
        if not box.contains(old_box) and not (operation.get("trim") and overlaps(box, old_box) > .3):
            raise ValueError("新的裁图未覆盖现有目标")
        _materialize(page, job, item, box)["preview_source"] = "verified_pdf_crop"
        if operation.get("composed_context"):
            item["composed_context"] = True
        for part in included:
            part["filter_reason"] = "子图已完整收录到同一原页的合并裁图"
        return {number}, operation
    if action != "bind_caption" or item["type"] not in {"image", "table"} or not item.get("source_bbox"):
        raise ValueError("修订记录的裁图操作与目标不匹配")
    caption_number = operation["caption_page"]
    caption_page = _page(pdf, caption_number)
    if abs(caption_number - number) > 1:
        raise ValueError("图注必须来自同页或相邻物理页")
    caption, boxes = _source_caption(caption_page, operation["caption_boxes"], item["type"], operation)
    affected = {number, caption_number}
    item.pop("caption_continuation", None)
    if continuation := operation.get("caption_continuation"):
        next_number = continuation["page"]
        if next_number != caption_number + 1:
            raise ValueError("图注续行必须来自紧接的物理页")
        next_page = _page(pdf, next_number)
        remainder, next_boxes = _source_caption(next_page, continuation["boxes"], item["type"], continuation)
        caption = f"{caption} {remainder}"
        item["caption_continuation"] = {"page_idx":next_number - 1,"bboxes":next_boxes}
        affected.add(next_number)
    if operation.get("markers"):
        markers = []
        for marker in operation["markers"]:
            text, marker_boxes = _source_caption(caption_page, [marker["box"]], item["type"],
                                                {"caption_prefix":marker["text"]})
            if text != marker["text"]:
                raise ValueError("原页存在额外文本而不只是子图编号")
            markers.append({"text":text, "bbox":marker_boxes[0]})
        item["caption_markers"] = markers
    if "from_sha256" in operation:
        previous = _exact_crop(job, items, number, item["type"], operation["from_sha256"])
        if " ".join(" ".join(previous.get(field, [])).split()) != caption or previous is item:
            raise ValueError("待转移的图注与原页不一致")
        for attr in (field, "caption_page_idx", "caption_bbox", "caption_bboxes", "caption_source", "caption_continuation"):
            previous.pop(attr, None)
    item.pop("caption_bbox", None)
    item.update({field:[caption], "caption_page_idx":caption_number - 1,
                 "caption_bboxes":boxes,
                 "caption_source":"shared_panel" if operation.get("shared_panel") else "verified_pdf_crop"})
    if "table_body" in operation:
        if item["type"] != "table" or not operation["table_body"].strip():
            raise ValueError("表格转写必须对应同一原页的表格")
        item["table_body"] = operation["table_body"]
    return affected, operation


async def apply_source_correction(pdf_path, job, audit, hooks, correction):
    digest, operations = correction
    if file_hash(pdf_path) != audit["revision"]:
        raise ValueError("复核记录与来源 PDF 版本不一致")
    items = [i.copy() for i in audit["items"]]
    with fitz.open(pdf_path) as pdf:
        try:
            changes = [_apply(pdf, job, items, operation) for operation in operations]
            numbers = sorted(set().union(*(pages for pages, _ in changes)))
            if not any(finding.get("page") in numbers for finding in audit["held"]):
                raise ValueError("修订未对应仍有疑点的原页")
        except (KeyError, OSError, TypeError, ValueError) as exc:
            return _record(audit, digest, confirmed=False, error=str(exc))
        kept = {n:[i for i in items if i["page_idx"] == n - 1 and not i.get("filter_reason")] for n in numbers}
        slots = asyncio.Semaphore(2)

        async def verify(n):
            page_changes = [change for pages, change in changes if n in pages]
            references = {page for change in page_changes if change["action"] == "confirm_existing"
                          for page in change.get("reference_pages", [])}
            evidence = {"changes":page_changes,
                        "findings":[i for i in audit["held"] if i.get("page") == n]}
            related = {p:kept[p] for p in kept if p != n and (abs(p - n) == 1 or p in references)}
            async with slots:
                return await review_page(pdf, n, kept[n], hooks, repair_evidence=evidence, related_pages=related)

        # Each check sees the same complete proposal. Drain the checks before closing the source.
        reports = await asyncio.gather(*(verify(n) for n in numbers), return_exceptions=True)
        for report in reports:
            if isinstance(report, BaseException):
                raise report
    confirmed = all(r["confirmed"] and not r["issues"] for r in reports)
    recorded = _record(audit, digest, confirmed=confirmed, reviews=reports)
    if not confirmed:
        return recorded
    held = [i for i in audit["held"] if i.get("page") not in numbers]
    return {**recorded, "items":sorted(items, key=lambda i:i["page_idx"]), "held":held,
            "status":"needs_review" if held else "accepted",
            "selected_pages":sorted(set(audit.get("selected_pages", [])) | set(numbers))}


def _record(audit, digest, **outcome):
    return {**audit, "source_correction_attempts":{**audit.get("source_correction_attempts", {}), digest:outcome}}
