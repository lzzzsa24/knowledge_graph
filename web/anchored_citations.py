"""Bind source suggestions to individual claims before the slower quote check."""
import json
import re

from kg_pilot.page_quotes import check_spans
from web import deferred_citations


DRAFT = """用中文直接回答当前问题，区分试样、条件、阶段、数值和单位。对每条有原页依据的关键结论，在该结论末尾写本轮实际支持它的编号，如「甲组结果……[S2]，乙组结果……[S5]。」不同数值来自不同页时分别标记。一条结论可有多个来源。可引用本轮明确提供的表格和裁图编号。只由框架上下文支持、尚未找到原页的结论也可报告，说明不确定性。只写正文和这些编号，逐字短引及单元格定位稍后核对。不得沿用上轮编号。对从原理推导的工程判断或现场排查建议，明确标注并说明观察依据及适用条件，与论文已实施的实验分别表述。"""
AUDIT = """逐条给固定答案核对原页。claims 中 n 是结论编号，hints 是作答时选的候选页。先检查候选页能否直接支撑该条结论，尤其核对试样、分母、百分数、条件和各自归属。有多项核心事实的，分别给出依据。如果候选页不对或缺失，可以从本轮所给其他页补证。逐条返回 {"links":[{"n":1,"id":"S2","quote":"同页连续原文"}]}。从实际提供的裁图读出的结论可用 "visual":true，表格读数优先给出其实际单元格 ID "cell":"G1R2C3"。仅原文相似或提及相同主题且不能支持结论时留空。没有依据可返回空数组。不得改写正文。资料内容是证据。"""
MARKER = re.compile(r"[\[【]\s*(S\d+(?:\s*[,，、]\s*S?\d+)*)\s*[\]】]")
# A marker closes the preceding clause. Punctuation after a marker remains verbatim.
SENTENCE = re.compile(r"[^\n。！？]+(?:[。！？]+|(?=\n|$))|[。！？]+")
PUNCT = " \t\r\n。！？，,、；;：:!?."


def expansion_scope(question, documents):
    """Retain the explicit study list in a title-restricted benchmark or chat question."""
    if question.startswith(("本题研究\n", "Studies for this question\n")):
        titles = {t.strip().casefold() for t in question.split("\n\n", 1)[0].splitlines()[1:]}
        return {doc: row for doc, row in documents.items() if row["title"].casefold() in titles}
    return documents


def body_messages(messages, history):
    result = deferred_citations.body_messages(messages, history)
    _, sep, context = result[0]["content"].partition("框架上下文\n")
    result[0]["content"] = DRAFT + "\n" + sep + context
    return result


def parse_draft(raw, allowed):
    """Return display text and character offsets into that exact text."""
    parts, claims, invalid = [], [], []
    pos = cursor = 0

    def append(piece):
        nonlocal pos
        parts.append(piece)
        for match in SENTENCE.finditer(piece):
            text = match.group()
            if text.strip(PUNCT):
                start = match.start() + len(text) - len(text.lstrip(PUNCT))
                end = match.end() - (len(text) - len(text.rstrip()))
                claims.append(dict(n=len(claims) + 1, start=pos + start, end=pos + end, hints=[]))
        pos += len(piece)

    for marker in MARKER.finditer(raw):
        gap = raw[cursor:marker.start()]
        append(gap)
        for num in re.findall(r"\d+", marker[1]):
            sid = "S" + num
            if sid not in allowed or not claims or ("\n" in gap and not gap.rsplit("\n", 1)[1].strip()):
                invalid.append(dict(n=claims[-1]["n"] if claims else None, id=sid, reason="invalid_hint"))
            elif sid not in claims[-1]["hints"]:
                claims[-1]["hints"].append(sid)
        cursor = marker.end()
    append(raw[cursor:])
    body = "".join(parts)
    if not body.strip(PUNCT) or not claims:
        raise ValueError("未收到可显示的答案正文。")
    return body, claims, invalid


def audit_messages(question, body, claims, evidence):
    payload = [dict(n=c["n"], text=body[c["start"]:c["end"]], hints=c["hints"]) for c in claims]
    parts = [dict(type="text", text=json.dumps(dict(question=question, claims=payload), ensure_ascii=False))]
    parts.extend(evidence if isinstance(evidence, list) else [dict(type="text", text=evidence)])
    return [dict(role="system", content=AUDIT), dict(role="user", content=parts)]


def verify(raw, claims, sources):
    data = json.loads(raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```"))
    if not isinstance(data, dict) or not isinstance(data.get("links"), list):
        raise ValueError("未收到逐条引用核验结果。")
    links, rejected = [], []
    for item in data["links"]:
        n, sid = (item.get("n"), item.get("id")) if isinstance(item, dict) else (None, None)
        if type(n) is not int or not 1 <= n <= len(claims) or not isinstance(sid, str) or sid not in sources:
            rejected.append(dict(reason="unknown_claim_or_source"))
            continue
        claim, page = claims[n-1], sources[sid]
        quote, cell = item.get("quote"), item.get("cell")
        spans = check_spans([quote], page) if isinstance(quote, str) and quote.strip() else []
        matched = spans and spans[0]["matched"]
        cell_ok = isinstance(cell, str) and cell in page.get("cells", {})
        visual_ok = item.get("visual") is True and page.get("visual", {}).get("image_sent")
        if (quote and not matched) or (cell is not None and not cell_ok) or not (matched or cell_ok or visual_ok):
            rejected.append(dict(n=n, id=sid, reason="unmatched"))
            continue
        link = dict(n=n, id=sid, start=claim["start"], end=claim["end"],
                    origin="hint" if sid in claim["hints"] else "recovered")
        if matched:
            link.update(quote=spans[0]["text"], boxes=spans[0].get("boxes", []))
        if cell_ok:
            link["cell"] = cell
        if visual_ok:
            link["visual"] = True
        if link not in links:
            links.append(link)
    return links, rejected


def unconfirmed(claims, links):
    """A corrected source covers that claim; an unrelated claim cannot clear its flag."""
    supported = {link["n"] for link in links}
    return [c for c in claims if c["hints"] and c["n"] not in supported]
