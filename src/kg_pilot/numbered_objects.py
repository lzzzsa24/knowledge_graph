"""Resolve numbered figures and tables against the existing, revision-bound catalog."""
import json
import math
import re
import unicodedata

from kg_pilot.bilingual_retrieval import plan_query


NUMBER = r"(?:S?[0-9]+[A-Za-z]?|[IVXLCDM]+|[一二三四五六七八九十]+)"
LABEL = re.compile(r"(?:(?<![a-z])(?P<fig>fig(?:ure)?s?\.?|图)\s*|(?<![a-z])(?P<table>t\s*ables?\.?|表)\s*)"
                   rf"(?P<n>{NUMBER})(?![a-z0-9])", re.I)


def number_key(s):
    s = s.upper()
    if re.fullmatch(r"[IVXLCDM]+", s):
        vals = dict(zip("IVXLCDM", (1, 5, 10, 50, 100, 500, 1000)))
        return str(sum(-vals[x] if i+1 < len(s) and vals[x] < vals[s[i+1]] else vals[x] for i, x in enumerate(s)))
    if re.fullmatch("[一二三四五六七八九十]+", s):
        digits = "〇一二三四五六七八九"
        if "十" in s:
            a, b = s.split("十", 1)
            if len(a) <= 1 and len(b) <= 1 and a in digits and b in digits:
                return str((digits.index(a) if a else 1)*10 + (digits.index(b) if b else 0))
        if len(s) == 1:
            return str(digits.index(s))
    return s.lower()


def labels(text, *, caption=False):
    text = unicodedata.normalize("NFKC", text or "").strip()
    matches = [LABEL.match(text)] if caption else LABEL.finditer(text)
    result = []
    for match in matches:
        if not match:
            continue
        kind = "image" if match["fig"] else "table"
        result.append((kind, number_key(match["n"])))
        if not caption:
            # Figures 3 and 4; 图3、4. A following (d) denotes a panel of the same figure.
            tail = text[match.end():]
            while more := re.match(rf"\s*(?:、|和|与|\band\b|&)\s*({NUMBER})(?![a-z0-9])", tail, re.I):
                result.append((kind, number_key(more[1])))
                tail = tail[more.end():]
    return list(dict.fromkeys(result))


def caption_pages(path, doc, sha, wanted):
    """Recover page-only links from existing text blocks when the gallery lacks a crop."""
    if not path.is_file():
        return []
    found = {}
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            el = json.loads(line)
            if el.get("document_sha256") != sha or el.get("doc_id") != doc:
                continue
            text = unicodedata.normalize("NFKC", el.get("text") or "").strip()
            match = LABEL.match(text)
            if not match or not re.match(r"\s*[.:：]", text[match.end():]):
                continue
            if wanted in labels(text, caption=True):
                found.setdefault(el["pdf_page"], text[:600])
    return sorted(found.items())


def ranked_papers(question, catalog):
    """Use explicit identities first; otherwise require discriminative subject metadata."""
    if not catalog:
        return []
    plan = plan_query(question, catalog)
    explicit = plan.title_docs or plan.entity_docs or plan.identifier_docs
    if plan.title_docs:
        return sorted(plan.title_docs)
    docs = {d:p for d,p in catalog.items() if not explicit or d in explicit}
    if len(docs) == 1:
        return list(docs)
    # The text before “Fig. 3” usually identifies the paper; the rest asks
    # about a plotted variable and can strongly resemble a different paper.
    label = LABEL.search(question)
    if label and len(question[:label.start()].strip()) >= 5:
        question = question[:label.start()]
        plan = plan_query(question)
    cues = set()
    for concept in plan.concepts:
        cues.update(p.casefold() for p in concept.phrases if len(p) >= 3 and not p.isdigit())
    for word in re.findall(r"[\u3400-\u9fff]{2,}", question):
        cues.update(word[i:i+n] for n in (2,3,4) for i in range(len(word)-n+1))
    scores = {doc: 0.0 for doc in docs}
    for term in cues:
        matches = []
        for doc, paper in docs.items():
            title = str(paper.get("title") or "").casefold()
            summary = str(paper.get("relevance_reason") or "").casefold()
            if term in title or term in summary:
                matches.append((doc, 2 if term in title else 1))
        if not matches or len(matches) == len(docs):
            continue
        weight = math.log((1+len(docs))/(1+len(matches)))
        for doc, factor in matches:
            scores[doc] += weight*factor
    order = sorted(scores, key=scores.get, reverse=True)
    best, second = scores[order[0]], scores[order[1]]
    if best >= 2 and best >= second * 1.25:
        return order[:1]
    return []


def markdown_grids(body):
    """Keep distinct header groups, including tables with two stacked experiments."""
    grids, lines = [], []
    for line in (body or "").splitlines() + [""]:
        if line.strip().startswith("|") and line.strip().endswith("|"):
            lines.append([v.strip() for v in line.strip()[1:-1].split("|")])
        else:
            if len(lines) >= 3 and all(re.fullmatch(r":?-+:?", x) for x in lines[1]):
                grid = [lines[0], *lines[2:]]
                if all(len(row) == len(grid[0]) for row in grid):
                    grids.append(grid)
            lines = []
    return grids


def cell_records(grids, boxes=None):
    records = {}
    for g, grid in enumerate(grids, 1):
        for r, row in enumerate(grid[1:], 1):
            for c, value in enumerate(row):
                if value is None or not str(value).strip():
                    continue
                cell = {"group": g, "group_header": str(grid[0][0] or ""), "row": r+1, "col": c+1, "value": str(value),
                        "column": str(grid[0][c] or ""), "row_label": " · ".join(str(x) for x in row[:min(c,2)] if x)}
                if boxes and r < len(boxes) and c < len(boxes[r]) and boxes[r][c]:
                    cell["pdf_bbox"] = boxes[r][c]
                records[f"G{g}R{r+1}C{c+1}"] = cell
    return records


def link_named_objects(answer, sources):
    """An explicit 'Fig. 4' in a single-paper answer can link to its unique local object."""
    if not isinstance(answer, str) or len({s["doc_id"] for s in sources}) != 1:
        return answer
    by_label = {}
    for s in sources:
        if s.get("visual"):
            for label in labels(s["visual"]["label"]):
                by_label.setdefault(label, []).append(s["id"])
    used = set(re.findall(r"\[(S\d+)\]", answer))
    def bind(match):
        ids = by_label.get(("image" if match["fig"] else "table", number_key(match["n"])), [])
        if len(ids) != 1 or ids[0] in used:
            return match[0]
        used.add(ids[0])
        return match[0] + "[" + ids[0] + "]"
    return LABEL.sub(bind, answer)
