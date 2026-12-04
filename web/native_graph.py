"""Browse published LightRAG graphs and resolve relation evidence to physical PDF pages."""

from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from threading import Lock
from urllib.parse import quote, urlencode
from xml.etree import ElementTree

from kg_pilot import native_library
from kg_pilot.pipeline import read_json


_GRAPHML = "{http://graphml.graphdrawing.org/xmlns}"
_SEP = "<SEP>"
_STORE_FIELDS = {"library": "storage", "gao_adeia": "retained_storage"}
_NODE_FIELDS = ("description", "entity_id", "entity_type")
_EDGE_FIELDS = ("description", "keywords", "weight")
_load_lock = Lock()
_catalog_lock = Lock()
_property_lock = Lock()


def _relation_key(source, target):
    return tuple(sorted((source, target)))


@lru_cache(maxsize=8)
def _topology(storage, generation, doc_id):
    entities = set(read_json(storage / "kv_store_full_entities.json").get(doc_id, {}).get("entity_names", ()))
    relations = {_relation_key(*pair) for pair in
                 read_json(storage / "kv_store_full_relations.json").get(doc_id, {}).get("relation_pairs", ())}
    return _make_topology(entities, relations)


def _make_topology(entities, relations):
    neighbors = {name: set() for name in entities}
    for source, target in relations:
        neighbors.setdefault(source, set()).add(target)
        neighbors.setdefault(target, set()).add(source)
    ranked = sorted(neighbors, key=lambda name: (-len(neighbors[name]), name.casefold(), name))
    return neighbors, relations, ranked


def _graph_properties(path, nodes, relations, node_fields=None, edge_fields=None):
    """Retain the requested rows and fields from the shared GraphML file."""
    keys, node_rows, edge_rows = {}, {}, {}
    graph = None
    try:
        with path.open("rb") as stream:
            for event, elem in ElementTree.iterparse(stream, events=("start", "end")):
                if event == "start":
                    if elem.tag == _GRAPHML + "graph":
                        graph = elem
                    continue
                if elem.tag == _GRAPHML + "key":
                    keys[elem.attrib["id"]] = elem.attrib["attr.name"]
                elif graph is not None and elem.tag == _GRAPHML + "node":
                    name = elem.attrib["id"]
                    if name in nodes:
                        node_rows[name] = _read_graphml_fields(elem, keys, node_fields)
                    graph.remove(elem)
                elif graph is not None and elem.tag == _GRAPHML + "edge":
                    pair = _relation_key(elem.attrib["source"], elem.attrib["target"])
                    if pair in relations:
                        edge_rows[pair] = _read_graphml_fields(elem, keys, edge_fields)
                    graph.remove(elem)
    except ElementTree.ParseError as exc:
        raise ValueError("Invalid published GraphML") from exc
    return node_rows, edge_rows


def _read_graphml_fields(element, key_names, fields):
    rows = ((key_names[item.attrib["key"]], item.text) for item in element)
    return {name: value for name, value in rows if fields is None or name in fields}


def _physical_pages(chunk, page_count):
    start, end = chunk.get("page_idx"), chunk.get("page_idx_end")
    end = start if end is None else end
    if type(start) is int and type(end) is int and 0 <= start <= end < page_count:
        return start + 1, end + 1
    return None


@lru_cache(maxsize=4)
def _details(storage, generation, doc_id, page_count):
    nodes, relations, _ = _topology(storage, generation, doc_id)
    node_rows, edge_rows = _graph_properties(storage / "graph_chunk_entity_relation.graphml", nodes, relations)
    chunk_pages = {chunk_id: _physical_pages(chunk, page_count) for chunk_id, chunk in
                   read_json(storage / "kv_store_text_chunks.json").items() if chunk.get("full_doc_id") == doc_id}
    tracking_file = storage / "kv_store_relation_chunks.json"
    tracking = read_json(tracking_file) if tracking_file.is_file() else {}
    provenance = {}
    for pair in relations:
        attrs = edge_rows.get(pair, {})
        ids = set((attrs.get("source_id") or "").split(_SEP))
        ids.update(tracking.get(_SEP.join(pair), {}).get("chunk_ids", ()))
        provenance[pair] = sorted({chunk_pages[c] for c in ids if chunk_pages.get(c)})
    return node_rows, edge_rows, provenance


def _visible_nodes(neighbors, ranked, label, depth, min_degree, limit):
    if label == "*" and label not in neighbors:
        return [node for node in ranked if len(neighbors[node]) >= min_degree][:limit]
    level = deque([(label, 0)]) if label in neighbors else deque()
    seen = {label}
    selected = []
    rank = {name: index for index, name in enumerate(ranked)}
    while level and len(selected) < limit:
        node, distance = level.popleft()
        selected.append(node)
        if distance < depth:
            for other in sorted(neighbors[node] - seen, key=rank.__getitem__):
                seen.add(other)
                if len(neighbors[other]) >= min_degree:
                    level.append((other, distance + 1))
    return selected


def _public_properties(row, fields):
    return {name: row[name] for name in fields if row.get(name)}


def read_graph(pilot, doc_id, *, label="*", depth=3, min_degree=0, limit=120, labels_only=False):
    manifest_path = native_library.directory(pilot) / "manifest.json"
    for attempt in range(2):
        manifest = read_json(manifest_path)
        doc = manifest["documents"].get(doc_id)
        if not doc:
            return None
        generation = manifest["generation"]
        field = _STORE_FIELDS[doc["index"]]
        storage = pilot / manifest[field]
        try:
            with _load_lock:
                neighbors, relations, ranked = _topology(storage, generation, doc_id)
                if labels_only:
                    result = ranked
                else:
                    selected = _visible_nodes(neighbors, ranked, label, depth, min_degree, limit)
                    if selected:
                        node_rows, edge_rows, page_rows = _details(storage, generation, doc_id, doc["pages"])
                    else:
                        node_rows, edge_rows, page_rows = {}, {}, {}
            if not labels_only:
                visible = set(selected)
                # A bound document scope and the checked physical page range determine every PDF link.
                pdf = f"/api/papers/{quote(doc_id, safe='')}/pdf?{urlencode({'revision': doc['sha256']})}"
                edges = []
                for a, b in sorted((a, b) for a, b in relations if a in visible and b in visible):
                    attrs = _public_properties(edge_rows.get((a, b), {}), _EDGE_FIELDS)
                    pages = [{"page": start, "page_end": end, "href": f"{pdf}#page={start}"}
                             for start, end in page_rows.get((a, b), ())]
                    edge_id = sha256(_SEP.join((a, b)).encode()).hexdigest()
                    edges.append({"id": edge_id, "source": a, "target": b, "properties": attrs, "evidence": pages})
                result = {"nodes": [{"id": node, "labels": [node], "properties": _public_properties(
                    node_rows.get(node, {}), _NODE_FIELDS)} for node in selected],
                          "edges": edges}
        except (OSError, KeyError, ValueError):
            if attempt or read_json(manifest_path)["generation"] == generation:
                raise
            continue
        if read_json(manifest_path)["generation"] == generation:
            return result
    raise ValueError("Index changed during graph read")


@dataclass(frozen=True)
class _Paper:
    id: str
    title: str
    pages: int
    revision: str


@dataclass
class _CatalogTopology:
    neighbors: dict
    relations: set
    ranked: list
    papers: dict


@lru_cache(maxsize=2)
def _catalog_topology(storage, generation, papers):
    full_entities = read_json(storage / "kv_store_full_entities.json")
    full_relations = read_json(storage / "kv_store_full_relations.json")
    by_paper = {}
    entities, relations = set(), set()
    for paper in papers:
        names = set(full_entities.get(paper.id, {}).get("entity_names", ()))
        pairs = {_relation_key(*pair) for pair in full_relations.get(paper.id, {}).get("relation_pairs", ())}
        by_paper[paper.id] = (names, pairs)
        entities.update(names)
        relations.update(pairs)
    neighbors, relations, ranked = _make_topology(entities, relations)
    return _CatalogTopology(neighbors, relations, ranked, by_paper)


@lru_cache(maxsize=2)
def _catalog_details(storage, generation, papers):
    topology = _catalog_topology(storage, generation, papers)
    node_rows, edge_rows = _graph_properties(
        storage / "graph_chunk_entity_relation.graphml", topology.neighbors, topology.relations,
        node_fields=_NODE_FIELDS, edge_fields=(*_EDGE_FIELDS, "source_id"),
    )
    published = {paper.id: paper for paper in papers}
    chunk_pages = {}
    for chunk_id, chunk in read_json(storage / "kv_store_text_chunks.json").items():
        paper = published.get(chunk.get("full_doc_id"))
        if paper and (pages := _physical_pages(chunk, paper.pages)):
            chunk_pages[chunk_id] = (paper.id, *pages)

    tracking_file = storage / "kv_store_relation_chunks.json"
    tracking = read_json(tracking_file) if tracking_file.is_file() else {}
    evidence = {}
    for pair in topology.relations:
        attrs = edge_rows.get(pair, {})
        ids = (attrs.pop("source_id", None) or "").split(_SEP)
        locators = set()
        for chunk_id in (*ids, *tracking.get(_SEP.join(pair), {}).get("chunk_ids", ())):
            if (locator := chunk_pages.get(chunk_id)) and pair in topology.papers[locator[0]][1]:
                locators.add(locator)
        if locators:
            evidence[pair] = tuple(sorted(locators))
    return node_rows, edge_rows, evidence


def _catalog_views(pilot, manifest, doc_id, selected_store=None):
    """Build a view of each relevant store with its original entity identity."""
    generation = manifest["generation"]
    grouped = {store: [] for store in _STORE_FIELDS}
    for paper_id, row in sorted(manifest["documents"].items()):
        if row["index"] in grouped:
            grouped[row["index"]].append(_Paper(paper_id, row.get("title") or paper_id, row["pages"], row["sha256"]))
    views = {}
    for store, papers in grouped.items():
        if not papers or (selected_store and store != selected_store):
            continue
        key = (pilot / manifest[_STORE_FIELDS[store]], generation, tuple(papers))
        with _catalog_lock:
            topology = _catalog_topology(*key)
        view = _make_topology(*topology.papers[doc_id]) if doc_id else (topology.neighbors, topology.relations, topology.ranked)
        views[store] = (key, *view)
    return views


def _rank_catalog_nodes(views):
    candidates = ((store, name, len(view[1][name])) for store, view in views.items() for name in view[3])
    return sorted(candidates, key=lambda row: (-row[2], row[1].casefold(), row[1], row[0]))


def _find_labels(views, query, limit=60):
    query = query.strip().casefold()
    terms = query.split()
    categories = [[], [], []]
    for store, name, _ in _rank_catalog_nodes(views):
        folded = name.casefold()
        if not query:
            bucket = 0
        elif folded == query:
            bucket = 0
        elif folded.startswith(query):
            bucket = 1
        elif all(term in folded for term in terms):
            bucket = 2
        else:
            continue
        if len(categories[bucket]) < limit:
            categories[bucket].append({"id": f"{store}:{name}", "label": name, "store": store})
    return [item for group in categories for item in group][:limit]


def _relation_sources(locators, papers, doc_id):
    result = []
    for paper_id, start, end in locators:
        if not doc_id or paper_id == doc_id:
            paper = papers[paper_id]
            pdf = f"/api/papers/{quote(paper.id, safe='')}/pdf?{urlencode({'revision': paper.revision})}"
            result.append({"doc_id": paper.id, "title": paper.title, "page": start, "page_end": end,
                           "href": f"{pdf}#page={start}"})
    return sorted(result, key=lambda item: (item["title"].casefold(), item["doc_id"], item["page"], item["page_end"]))


def _catalog_result(views, doc_id, label, depth, min_degree, limit):
    result = {"nodes": [], "edges": []}
    selected = {}
    if label == "*":
        ranked = [(store, name) for store, name, degree in _rank_catalog_nodes(views) if degree >= min_degree]
        for store, name in ranked[:limit]:
            selected.setdefault(store, []).append(name)
    else:
        store, _, name = label.partition(":")
        if store in views:
            _, neighbors, _, ranked = views[store]
            selected[store] = _visible_nodes(neighbors, ranked, name, depth, min_degree, limit) if name in neighbors else []
    for store, names in selected.items():
        if not names:
            continue
        key, neighbors, relations, _ = views[store]
        # The current view limits links to its selected endpoints.
        visible = set(names)
        pairs = sorted({pair for name in names for other in neighbors[name] & visible
                        if (pair := _relation_key(name, other)) in relations})
        with _property_lock:
            node_rows, edge_rows, evidence = _catalog_details(*key)
        papers = {paper.id: paper for paper in key[2]}
        result["nodes"].extend({"id": f"{store}:{name}", "labels": [name],
                                "properties": _public_properties(node_rows.get(name, {}), _NODE_FIELDS)}
                               for name in names)
        for source, target in pairs:
            edge_id = sha256("\0".join((store, source, target)).encode()).hexdigest()
            result["edges"].append({
                "id": edge_id, "source": f"{store}:{source}", "target": f"{store}:{target}",
                "properties": _public_properties(edge_rows.get((source, target), {}), _EDGE_FIELDS),
                "evidence": _relation_sources(evidence.get((source, target), ()), papers, doc_id),
            })
    return result


def read_catalog_graph(pilot, *, doc_id=None, label="*", depth=3, min_degree=0, limit=120,
                       labels_only=False, query=""):
    manifest_path = native_library.directory(pilot) / "manifest.json"
    for attempt in range(2):
        manifest = read_json(manifest_path)
        generation = manifest["generation"]
        doc = manifest["documents"].get(doc_id)
        if doc_id and not doc:
            return None
        store = doc["index"] if doc else None
        if not labels_only and label != "*":
            label_store = label.partition(":")[0]
            if label_store not in _STORE_FIELDS or (store and store != label_store):
                return {"nodes": [], "edges": []}
            store = label_store
        try:
            views = _catalog_views(pilot, manifest, doc_id, store)
            result = (_find_labels(views, query) if labels_only else
                      _catalog_result(views, doc_id, label, depth, min_degree, limit))
        except (OSError, KeyError, ValueError):
            if attempt or read_json(manifest_path)["generation"] == generation:
                raise
            continue
        if read_json(manifest_path)["generation"] == generation:
            return result
    raise ValueError("Index changed during graph read")
