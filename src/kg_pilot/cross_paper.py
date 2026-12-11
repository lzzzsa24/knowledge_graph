"""Retrieve original pages independently for each side of a literature comparison."""
import json
import re
import unicodedata
from itertools import product

from kg_pilot import native_library, qa
from kg_pilot.bilingual_retrieval import plan_query
from kg_pilot.pipeline import read_json


_MULTI = re.compile(
    r"跨(?:文献|论文|研究)|(?:[两三四多几各每]|不同)(?:篇|份|项研究|种文献)|"
    r"另[一有](?:篇|项|份)|(?:另|再|独立)找|各找一|找两(?:项|份|种)|分别引(?:用|原文)|前者.{0,120}后者|"
    r"\b(?:across (?:papers|studies)|(?:both|two|three|different|each|other) (?:papers?|studies|articles?))\b", re.I)
_COMPARE = re.compile(r"比较|对比|对照|异同|分别|两者|二者|\b(?:compare|contrast|versus|vs\.?)\b", re.I)
_PAIR = re.compile(r"与|和|、|两种|两条|两家|两者|二者|前者|后者|[？?].+[？?]|\b(?:and|between|versus|vs)\b", re.I)


def comparison_candidate(question, history, document_count):
    if document_count < 2:
        return False
    return bool(_MULTI.search(question) or
                (_COMPARE.search(question) and _PAIR.search(question)) or
                (history and re.search(r"它们|这两|上述|these|them", question, re.I) and _MULTI.search(history[-1])))


PLAN_INSTRUCTION = """You plan local literature searches. Use only the user's question and prior user question, never answer it.
Return JSON {"subjects":[{"identity":"...","lookup":"..."}]}. Produce separate subjects only when evidence from distinct papers,
studies or product documents is required. A comparison between samples, figures or conditions within one paper returns an empty
list. For an ambiguous comparison return an empty list unless there are clearly separate research approaches or works.
For each of up to four subjects use English scientific search terms. identity describes what distinguishes that work:
preserve any given exact title, author, product ID, material, process or distinctive method. lookup describes the specific
evidence requested from that work in English. Include important conditions. Do not invent citations, titles, authors,
facts or numerical answers. If no authors or titles are given, describe each subject by its distinct experimental goal."""


def subjects(raw):
    try:
        obj = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I))
    except (ValueError, AttributeError):
        return []
    rows = obj.get("subjects") if isinstance(obj, dict) else None
    if not isinstance(rows, list) or not 2 <= len(rows) <= 4:
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k].strip() for k in ("identity", "lookup")):
            return []
        out.append({k: r[k].strip()[:500] for k in ("identity", "lookup")})
    return out if len({r["identity"].casefold() for r in out}) == len(out) else []


def title_scores(identity, catalog):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import linear_kernel
    def clean(s):
        return unicodedata.normalize("NFKC", s).replace("–", "-").replace("─", "-")
    tf = TfidfVectorizer(ngram_range=(1, 2), stop_words="english", strip_accents="unicode")
    titles = [clean(p["title"]) for p in catalog.values()]
    try:
        matrix = tf.fit_transform(titles)
    except ValueError:  # Titles without indexable words
        return dict.fromkeys(catalog, 0)
    return dict(zip(catalog, linear_kernel(tf.transform([clean(identity)]), matrix)[0]))


def subject_scope(identity, catalog):
    plan = plan_query(identity, catalog)
    # Generic words in publisher metadata can coincide with ordinary search
    # terms. Only explicit paper identities may close the search scope.
    return plan.title_docs or plan.identifier_docs or (plan.entity_docs if plan.identity_names else ()) or set(catalog)


def covers_subjects(facets, sources):
    cited = {s["doc_id"] for s in sources}
    options = [cited.intersection(f["documents"]) for f in facets]
    return any(len(set(choice)) == len(facets) for choice in product(*options))


def _chunk_matches(stores, documents, candidates, vector):
    for permitted, index in stores:
        scope = {d: documents[d] for d in permitted & candidates}
        if not scope:
            continue
        limit = sum(row["chunks"] for row in scope.values())
        for doc, start, end, score, _, _ in index.matches(vector, limit, scope, restricted=True):
            yield doc, start, end, score


def _subject_pages(facet, catalog, documents, stores, identity_vector, lookup_vector):
    candidates = subject_scope(facet["identity"], catalog)
    title = title_scores(facet["identity"], catalog)
    scores = {}
    for doc, _, _, score in _chunk_matches(stores, documents, candidates, identity_vector):
        scores[doc] = max(scores.get(doc, -1), score)
    if not scores:
        return {**facet, "documents": [], "pages": []}
    # Two searches may resolve to the same work. Do not force a second paper
    # into the answer just to satisfy a requested comparison.
    doc = min(scores, key=lambda d: (-(scores[d] + title[d]), d))
    pages = {}
    for _, start, end, score in _chunk_matches(stores, documents, {doc}, lookup_vector):
        for n in range(start, end + 1):
            pages[n] = max(pages.get(n, -1), score)
    order = sorted(pages, key=lambda n: (-pages[n], n))
    first = catalog[doc].get("content_start_pdf_page")
    if type(first) is not int or not 1 <= first <= documents[doc]["pages"]:
        first = 1
    page_ids = list(dict.fromkeys([*order[:1], first, *order[1:]]))[:3]
    selected = [(doc, n) for n in page_ids]
    # A distinctive mechanism or method may appear only in the body. When the
    # original chunk vectors disagree with title ranking, include one physical
    # page from their preferred paper for the answer model to check.
    by_content = min(scores, key=lambda d: (-scores[d], d))
    if by_content != doc:
        matches = _chunk_matches(stores, documents, {by_content}, lookup_vector)
        best = max(matches, key=lambda hit: hit[3], default=None)
        if best:
            selected.append((by_content, best[1]))
    return {**facet, "documents": list(dict.fromkeys(d for d, _ in selected)), "pages": selected}


def evidence(index_pilot, manifest, documents, papers, facets):
    catalog = {doc: papers[doc] for doc, meta in documents.items()
               if doc in papers and papers[doc]["sha256"] == meta["sha256"]}
    if len(catalog) < 2:
        return []
    queries = [facet[k] for facet in facets for k in ("identity", "lookup")]
    with qa._QUERY_LOCK:
        vectors = qa.retrieval_model().encode(queries, normalize_embeddings=True, show_progress_bar=False)
    stores = []
    for label, field in (("library", "storage"), ("gao_adeia", "retained_storage")):
        permitted = {doc for doc in catalog if documents[doc]["index"] == label}
        if permitted:
            stores.append((permitted, native_library.NativeChunkIndex(index_pilot / manifest[field])))
    selections = [_subject_pages(f, catalog, documents, stores, vectors[i*2], vectors[i*2+1])
                  for i, f in enumerate(facets)]
    current = read_json(native_library.directory(index_pilot) / "manifest.json")
    if (current["generation"], current["storage"]) != (manifest["generation"], manifest["storage"]):
        raise qa.QAError("跨文献取证期间索引版本已更新，请重试。")
    return selections
