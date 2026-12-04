"""Build a private, read-only query projection from the published native stores.

Keep original float32 vectors. Graphs from independent stores keep their own
entity identities. No extraction, embedding or writes to the publisher occur.
"""
from __future__ import annotations

import base64
import json
import mmap
import re
import tempfile

import networkx as nx

from kg_pilot.pipeline import read_json


def _vector_rows(path):
    # NanoVectorDB stores metadata first and a single, potentially GB-sized
    # base64 matrix last. Parse records incrementally to bound peak memory.
    decoder = json.JSONDecoder()
    with path.open(encoding="utf-8") as stream:
        buf = stream.read(65536)
        header = re.match(r'\s*\{\s*"embedding_dim"\s*:\s*1024\s*,\s*"data"\s*:\s*\[', buf)
        if not header:
            raise ValueError("Unsupported native vector file header")
        pos = header.end()
        while True:
            if len(buf) - pos < 8192:
                buf = buf[pos:] + stream.read(65536)
                pos = 0
            while pos < len(buf) and buf[pos] in " \n\t\r,":
                pos += 1
            if buf[pos:pos + 1] == "]":
                return
            try:
                row, end = decoder.raw_decode(buf, pos)
            except json.JSONDecodeError:
                more = stream.read(65536)
                if not more:
                    raise ValueError("Incomplete native vector metadata") from None
                buf, pos = buf[pos:] + more, 0
                continue
            yield row
            pos = end


def _write_vectors(target, kind, stores):
    with target.open("wb") as output, tempfile.TemporaryFile() as vectors:
        output.write(b'{"embedding_dim":1024,"data":[')
        first = True
        for directory, chunks, names, edges, suffix in stores:
            path = directory / f"vdb_{kind}.json"
            with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
                marker = b'"matrix": "'
                offset = mapped.rfind(marker)
                if offset < 0:
                    raise ValueError("Missing native vector matrix")
                offset += len(marker)
                total = 0
                for index, row in enumerate(_vector_rows(path)):
                    total += 1
                    identity = row["__id__"]
                    if kind == "chunks":
                        if identity not in chunks:
                            continue
                        record = {k: chunks[identity][k] for k in ("content", "file_path", "full_doc_id")}
                        record["vector"] = row["vector"]
                    elif kind == "entities":
                        if row["entity_name"] not in names:
                            continue
                        record = {"entity_name": names[row["entity_name"]]}
                    else:
                        a, b = row["src_id"], row["tgt_id"]
                        if (a, b) not in edges and (b, a) not in edges:
                            continue
                        record = {"src_id": names[a], "tgt_id": names[b]}
                    record["__id__"] = identity + suffix
                    if not first:
                        output.write(b",")
                    output.write(json.dumps(record, ensure_ascii=True).encode("ascii"))
                    first = False
                    start, end = index * 4096, (index + 1) * 4096
                    encoded = mapped[offset + start // 3 * 4: offset + (end + 2) // 3 * 4]
                    vector = base64.b64decode(encoded, validate=True)[start % 3:start % 3 + 4096]
                    if len(vector) != 4096:
                        raise ValueError("Incomplete native vector")
                    vectors.write(vector)
                matrix_end = offset + (total * 4096 + 2) // 3 * 4
                if mapped[matrix_end:matrix_end + 1] != b'"':
                    raise ValueError("Native vector count differs from metadata")
        output.write(b'],"matrix":"')
        vectors.seek(0)
        while block := vectors.read(3 * 1024 * 1024):
            output.write(base64.b64encode(block))
        output.write(b'"}')


def _supported(attrs, full, allowed_chunks, restricted):
    ids = attrs.get("source_id", "").split("<SEP>")
    if not all(k in allowed_chunks for k in ids):
        return False
    if restricted:
        if full:
            return bool(full["chunk_ids"]) and all(k in allowed_chunks for k in full["chunk_ids"])
        return not attrs.get("truncate")
    return True


def project(pilot, manifest, documents, target, *, crop_digests=None):
    from lightrag.utils import make_relation_chunk_key

    graph = nx.Graph()
    stores, records, locators = [], {}, {}
    for slot, field, suffix in (("library", "storage", ""), ("gao_adeia", "retained_storage", "@retained")):
        docs = {k: v for k, v in documents.items() if v["index"] == slot}
        if not docs:
            continue
        directory = pilot / manifest[field]
        original = read_json(directory / "kv_store_text_chunks.json")
        restricted = any(row["full_doc_id"] not in docs for row in original.values())
        chunks = {}
        for key, row in original.items():
            doc = row["full_doc_id"]
            if doc not in docs:
                continue
            start = row["page_idx"]
            end = row.get("page_idx_end")
            end = start if end is None else end
            if not 0 <= start <= end < docs[doc]["pages"]:
                raise ValueError("Invalid physical page in published native chunk")
            locator = "KGREF" + str(len(locators) + 1)
            projected_id = key + suffix
            locators[locator] = (doc, start + 1, end + 1, projected_id)
            if crop_digests is not None and row.get("is_multimodal"):
                # Use only the content-addressed basename. The PDF gallery checks
                # document, revision, page and digest before opening a local file.
                match = re.search(r"(?mi)^(?:Image|Table|Equation) Path:[^\r\n]*[/\\]p\d+-([a-f0-9]{64})\.png\s*$", row["content"])
                if match:
                    crop_digests[projected_id] = match[1]
            chunks[key] = {**row, "file_path": locator, "_id": key + suffix}
            records[key + suffix] = chunks[key]
        if len(chunks) != sum(d["chunks"] for d in docs.values()):
            raise ValueError("Published chunk coverage changed")
        original_graph = nx.read_graphml(directory / "graph_chunk_entity_relation.graphml")
        node_sources = read_json(directory / "kv_store_entity_chunks.json") if restricted else {}
        edge_sources = read_json(directory / "kv_store_relation_chunks.json") if restricted else {}
        names, edges = {}, set()
        for node, attrs in original_graph.nodes(data=True):
            if _supported(attrs, node_sources.get(node), chunks, restricted):
                name = node
                while name in graph:
                    name += " 〔留存库〕"
                names[node] = name
                graph.add_node(name, **{**attrs, "entity_id": name, "source_id": "<SEP>".join(
                    k + suffix for k in attrs["source_id"].split("<SEP>"))})
        for a, b, attrs in original_graph.edges(data=True):
            if a in names and b in names and _supported(attrs, edge_sources.get(make_relation_chunk_key(a, b)), chunks, restricted):
                graph.add_edge(names[a], names[b], **{**attrs, "source_id": "<SEP>".join(
                    k + suffix for k in attrs["source_id"].split("<SEP>"))})
                edges.add((a, b))
        stores.append((directory, chunks, names, edges, suffix))
        del original, original_graph, node_sources, edge_sources
    nx.write_graphml(graph, target / "graph_chunk_entity_relation.graphml")
    with (target / "kv_store_text_chunks.json").open("w", encoding="utf-8") as stream:
        json.dump(records, stream, ensure_ascii=False)
    for kind in ("chunks", "entities", "relationships"):
        _write_vectors(target / f"vdb_{kind}.json", kind, stores)
    return locators
