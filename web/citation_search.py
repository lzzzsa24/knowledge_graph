"""Rank physical evidence pages for missing facts, within the caller's published library."""
import math
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path

STOP = set("a an and are as at be by for from in into is of on or the to via with was were under between based using used during than that their has have".split())


def tokens(text):
    text = unicodedata.normalize("NFKC", str(text)).casefold().replace("\u00ad", "")
    text = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", text)
    text = re.sub(r"[μµ]m\b", " um ", text).replace("°c", " celsius ")
    words = re.findall(r"[a-z]+[0-9]*|[0-9]+(?:\.[0-9]+)?|[\u3400-\u9fff]{2,}",text)
    return [w[:-1] if len(w)>4 and w.endswith("s") and not w.endswith(("ss","is","us")) else w
            for w in words if w not in STOP]


def page_record(text):
    words = tokens(text)
    return Counter(words), " " + " ".join(words) + " "


@lru_cache(maxsize=2)
def indexed_pages(dbfile, revision):
    # One record per physical page. A comparison can span several indexed text blocks.
    with closing(sqlite3.connect(dbfile.as_uri()+"?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT doc_id,pdf_page,text FROM evidence ORDER BY doc_id,pdf_page,rowid")
        grouped = defaultdict(list)
        for doc, page, text in rows:
            if isinstance(page,int) and text:
                grouped[doc,page].append(text)
    return {key:page_record("\n".join(parts)) for key,parts in grouped.items()}


def rank_pages(gap, candidates, titles, idf):
    phrases = list(dict.fromkeys(tuple(tokens(t)) for t in gap["terms"] if t))
    phrases = [p for p in phrases if p]
    weights = {w:idf.get(w,1) for p in phrases for w in p}
    if not weights:
        return []
    # Short discriminators such as alloy pairs, acronyms and a pitch with units
    # survive alongside longer queries that rarely appear verbatim in a PDF.
    ranked = []
    for key, (freq, text) in candidates.items():
        present = [w for w in weights if w in freq]
        if not present:
            continue
        matched = sum(weights[w] * (1 + min(2, math.log(freq[w])) * .18) for w in present)
        best, phrases_score = 0., 0.
        for phrase in phrases:
            denominator = sum(weights[w] for w in phrase)
            coverage = sum(weights[w] for w in phrase if w in freq)/denominator
            best = max(best,coverage)
            if len(phrase)>1 and " "+" ".join(phrase)+" " in text:
                phrases_score += min(12,denominator)*.85
        if best < .32 and len(present)<3:
            continue
        title = titles.get(key[0],set())
        title_score = sum(weights[w] for w in present if w in title)*.18
        score = (matched + phrases_score + title_score) * (.55 + .45*best)
        ranked.append((score,key))
    ranked.sort(key=lambda v:(-v[0],v[1]))
    return ranked


def select_pages(pilot, gaps, sources, documents, open_doc):
    if not gaps or not documents:
        return []
    existing = {(p["doc_id"],p["pdf_page"]) for p in sources.values()}
    dbfile = (Path(pilot)/"indexes/pilot.sqlite").resolve()
    pages = {}
    if dbfile.is_file():
        wal = Path(str(dbfile)+"-wal")
        stamp = (dbfile.stat().st_mtime_ns,dbfile.stat().st_size,wal.stat().st_mtime_ns if wal.exists() else 0)
        try:
            pages = {k:v for k,v in indexed_pages(dbfile,stamp).items()
                     if k[0] in documents and 1<=k[1]<=documents[k[0]]["pages"]}
        except sqlite3.OperationalError as exc:
            if "no such table: evidence" not in str(exc):
                raise
    local_docs = {sources[g["source"]]["doc_id"] for g in gaps if g.get("source") in sources}
    if len(documents)==1:
        local_docs.update(documents)
    for doc in local_docs & documents.keys():
        if all((doc,n) in pages for n in range(1,documents[doc]["pages"]+1)):
            continue
        with open_doc(doc) as pdf:
            for n,page in enumerate(pdf,1):
                if (doc,n) not in pages and n<=documents[doc]["pages"]:
                    pages[doc,n] = page_record(page.get_text())
    pages = {k:v for k,v in pages.items() if k not in existing}
    if not pages:
        return []
    vocab = {w for g in gaps for t in g["terms"] for w in tokens(t)}
    counts = Counter(w for freq,_ in pages.values() for w in vocab.intersection(freq))
    idf = {w:math.log1p((len(pages)-v+.5)/(v+.5))+.3 for w,v in counts.items()}
    titles = {d:set(tokens(meta.get("title",""))) for d,meta in documents.items()}
    per_claim = defaultdict(list)
    for index,gap in enumerate(gaps):
        sid = gap.get("source")
        if sid and sid not in sources:
            continue
        strict = sources[sid]["doc_id"] if sid and gap.get("scope") != "general" else None
        choices = {k:v for k,v in pages.items() if not strict or k[0]==strict}
        ranking = rank_pages(gap,choices,titles,idf)
        if ranking:
            per_claim[gap.get("n",index)].append(ranking)
    # Offer each distinct missing claim a page before spending its second slot.
    queues=[]
    for lists in per_claim.values():
        merged=Counter()
        for ranked in lists:
            peak=ranked[0][0]
            for pos,(score,key) in enumerate(ranked[:12]):
                merged[key] += (score/peak)/(1+pos*.65)
        queues.append([k for k,_ in merged.most_common(3)])
    selected=[]
    for depth in range(3):
        for queue in queues:
            if depth < len(queue) and queue[depth] not in selected:
                selected.append(queue[depth])
                if len(selected)==8:
                    return selected
    return selected

