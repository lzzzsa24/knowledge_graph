"""Locate individual short quotes on one revision-checked physical PDF page."""
import unicodedata

import pymupdf


def compact(text):
    return "".join(unicodedata.normalize("NFKC", text).translate(str.maketrans("–—−", "---")).split())


def _continues_column(left, right, last_text, next_text, page_size):
    """A sentence can wrap from the foot of the left column to the head of the right."""
    return (left.y1 >= page_size.height * 0.75 and right.y0 <= page_size.height * 0.25
            and 0 < right.x0 - left.x1 < page_size.width * 0.12
            and min(left.width, right.width) >= page_size.width * 0.25
            and 0.8 * left.height <= right.height <= 1.25 * left.height
            and last_text[-1] not in ".!?;:。！？；：" and next_text[0].islower())


def text_blocks(page):
    """Preserve PDF block and line boundaries, with boxes relative to the rendered page."""
    groups = []
    previous = None
    page_size = page.rect * page.derotation_matrix
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        first_in_block = True
        for line in block.get("lines", []):
            text = compact("".join(span["text"] for span in line["spans"]))
            if not text:
                continue
            rect = pymupdf.Rect(line["bbox"])
            continued = False
            if previous is not None:
                overlap = min(previous.x1, rect.x1) - max(previous.x0, rect.x0)
                continued = overlap > 0 and rect.y0 >= previous.y0 - 2
                if first_in_block:
                    # A paragraph and the bullet directly below it can be separate PDF
                    # blocks. Require a downward step in the same column in PDF points.
                    height = min(previous.height, rect.height)
                    gap = rect.y0 - previous.y1
                    continued = (height > 0 and -0.2 * height <= gap <= 2 * height
                                 and abs(rect.x0 - previous.x0) <= 2 * height
                                 and overlap >= 0.5 * min(previous.width, rect.width) and overlap > 0)
                    if not continued:
                        continued = _continues_column(previous, rect, groups[-1][-1][0], text, page_size)
            if not continued:
                groups.append([])
            box = (rect * page.rotation_matrix) & page.rect
            unit = [round(value / dimension, 6) for value, dimension in
                    zip(box, (page.rect.width, page.rect.height) * 2)] if not box.is_empty else None
            groups[-1].append((text, unit))
            previous = rect
            first_in_block = False
    return groups


def _joined_lines(lines):
    """Remove discretionary word breaks only on adjacent lines in the same column."""
    joined = []
    for i, (text, box) in enumerate(lines):
        text = text.replace("\u00ad", "")
        if box and i + 1 < len(lines) and len(text) >= 2 and text.endswith("-") and text[-2].isascii() and text[-2].isalpha():
            following, below = lines[i + 1]
            if (below and following[:1].isascii() and following[:1].islower()
                    and min(box[2], below[2]) > max(box[0], below[0])
                    and -0.002 <= below[1] - box[1] <= 2.5 * (box[3] - box[1])):
                text = text[:-1]
        joined.append((text, box))
    return joined


def _block_match(target, blocks, normalized=False):
    locations = []
    for lines in blocks:
        if normalized:
            lines = _joined_lines(lines)
        block = "".join(text for text, _ in lines)
        start = block.find(target)
        if start < 0:
            continue
        if block.find(target, start + 1) >= 0 or locations:
            return {"matched": True, "match": "block"}
        pos, boxes = 0, []
        for text, box in lines:
            if box and pos < start + len(target) and pos + len(text) > start:
                boxes.append(box)
            pos += len(text)
        locations.append(boxes)
    if locations:
        return {"matched": True, "match": "joined_lines" if normalized else "block", "boxes": locations[0]}
    return None


def check_span(value, page_text, blocks):
    quote = value.strip() if isinstance(value, str) else ""
    checked = {"text": quote, "matched": False}
    target = compact(quote)
    if len(quote) < 4 or not target:
        return checked
    match = _block_match(target, blocks)
    if match:
        return {**checked, **match}
    if target in page_text:
        return {**checked, "matched": True, "match": "page"}
    normalized = target.replace("\u00ad", "")
    if normalized and (match := _block_match(normalized, blocks, normalized=True)):
        return {**checked, **match}
    return checked


def check_spans(value, source):
    spans = [value] if isinstance(value, str) else value
    if not isinstance(spans, list):
        return []
    page_text = compact(source["text"])
    return [check_span(span, page_text, source.get("quote_blocks", [])) for span in spans]


def merge_repair(first, value, source):
    """A partially verified source keeps its original slots and successful matches."""
    if not first:
        return check_spans(value, source)
    if not isinstance(value, dict) and not any(span["matched"] for span in first):
        retry = check_spans(value, source)
        # Historical page-level replies could reselect the whole list. A shorter
        # reply has no slot assignments and cannot clear multiple original failures.
        if len(retry) >= len(first) and any(span["matched"] for span in retry):
            return retry
    if not isinstance(value, dict):
        # Older repair replies selected a new list for the whole page. Only
        # treat it as positional if the originally verified anchors stay put.
        retry = check_spans(value, source)
        anchors_preserved = all(compact(a["text"]) == compact(b["text"])
                                for a, b in zip(first, retry) if a["matched"])
        if len(retry) != len(first) or not anchors_preserved:
            seen = {compact(s["text"]) for s in first if s["matched"]}
            result = list(first)
            for span in retry:
                key = compact(span["text"])
                if span["matched"] and key not in seen:
                    result.append({**span, "supplemental": True})
                    seen.add(key)
            return result
        value = {str(i): row["text"] for i, row in enumerate(retry, 1) if row["matched"]}
    result = list(first)
    seen = {compact(s["text"]) for s in first if s["matched"]}
    for i, span in enumerate(first):
        if span["matched"] or str(i + 1) not in value:
            continue
        replacement = check_spans([value[str(i + 1)]], source)[0]
        key = compact(replacement["text"])
        if replacement["matched"] and key not in seen:
            result[i] = replacement
            seen.add(key)
    return result
