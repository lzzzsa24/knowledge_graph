import base64
import json

import networkx as nx
import numpy as np
from nano_vectordb.dbs import load_storage

from kg_pilot.native_query_index import project
from kg_pilot.native_query import source_chunks


def test_scoped_graph_and_vectors_across_both_stores(tmp_path):
    def save(path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    docs = {}
    for directory, doc, slot in (("main", "A", "library"), ("other", "B", "gao_adeia")):
        root = tmp_path / directory
        root.mkdir()
        docs[doc] = {"index": slot, "pages": 1, "chunks": 1}
        chunks = {"chunk-A": {"full_doc_id": doc, "page_idx": 0, "content": doc},
                  "chunk-X": {"full_doc_id": "outside", "page_idx": 0, "content": "outside"}}
        save(root / "kv_store_text_chunks.json", chunks)
        graph = nx.Graph()
        graph.add_node("Cu", source_id="chunk-A")
        graph.add_node("mixed", source_id="chunk-A", truncate="yes")
        graph.add_edge("Cu", "mixed", source_id="chunk-X")
        nx.write_graphml(graph, root / "graph_chunk_entity_relation.graphml")
        save(root / "kv_store_entity_chunks.json", {"mixed": {"chunk_ids": ["chunk-A", "chunk-X"]}})
        save(root / "kv_store_relation_chunks.json", {})
        for kind, rows in {
            "chunks": [{"__id__": k, "vector": "retained"} for k in chunks],
            "entities": [{"__id__": k, "entity_name": k} for k in graph],
            "relationships": [{"__id__": "edge", "src_id": "Cu", "tgt_id": "mixed"}],
        }.items():
            matrix = np.arange(1024 * len(rows), dtype=np.float32).reshape(len(rows), 1024)
            save(root / f"vdb_{kind}.json", {"embedding_dim": 1024, "data": rows,
                "matrix": base64.b64encode(matrix.tobytes()).decode()})
    target = tmp_path / "private"
    target.mkdir()
    locators = project(tmp_path, {"storage": "main", "retained_storage": "other"}, docs, target)
    assert {r[0] for r in locators.values()} == set(docs)
    assert {r[3] for r in locators.values()} == {"chunk-A", "chunk-A@retained"}
    assert set(nx.read_graphml(target / "graph_chunk_entity_relation.graphml")) == {"Cu", "Cu 〔留存库〕"}
    assert not load_storage(target / "vdb_relationships.json")["data"]
    chunks = load_storage(target / "vdb_chunks.json")
    assert {v["__id__"] for v in chunks["data"]} == {"chunk-A", "chunk-A@retained"}
    assert all(np.array_equal(v, np.arange(1024, dtype=np.float32)) for v in chunks["matrix"])


def test_native_graph_sources_survive_an_unrelated_document_reference():
    direct = ("paper-A", 1, 2, "chunk-a")
    figure = ("paper-B", 8, 8, "chunk-a@retained")
    data = {"references": [{"reference_id": "1", "file_path": "KGREF1"}],
            "relationships": [{"source_id": "chunk-a@retained<SEP>missing"}],
            "entities": [{"source_id": "chunk-a@retained", "description": "[2] KGREF1"}]}
    rows = source_chunks(data, {"KGREF1": direct}, {r[3]:r for r in (direct, figure)},
                         {"chunk-a@retained": "digest"})
    assert [(r["location"], r["reference"], r["crop"]) for r in rows] == [(figure, None, "digest"), (direct, "1", None)]
    assert rows[0]["graph"] and not rows[1]["graph"]
    assert source_chunks({"entities": [{"source_id":"outside"}]}, {}, {}, {}) == []
