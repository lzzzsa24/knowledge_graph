import json

import networkx as nx
from fastapi.testclient import TestClient

from kg_pilot import native_library
from web import server


def test_native_viewer_only_links_verified_pages_in_the_selected_document(tmp_path, monkeypatch):
    pilot = tmp_path / "pilot"
    root = native_library.directory(pilot)
    root.mkdir(parents=True)
    library = pilot / "published"
    retained = pilot / "retained"
    library.mkdir()
    retained.mkdir()
    revision = "a" * 64
    manifest = {
        "generation": 1,
        "storage": "published",
        "retained_storage": "retained",
        "documents": {
            "primary": {"index": "library", "pages": 6, "sha256": revision},
            "other": {"index": "gao_adeia", "pages": 2, "sha256": revision},
        },
    }

    def save(directory, name, data):
        (directory / name).write_text(json.dumps(data), encoding="utf-8")

    save(root, "manifest.json", manifest)
    save(library, "kv_store_full_entities.json", {"primary": {"entity_names": ["A", "B", "C", "D"]}})
    save(library, "kv_store_full_relations.json", {"primary": {"relation_pairs": [["B", "A"], ["B", "C"]]}})
    save(library, "kv_store_text_chunks.json", {
        "base": {"full_doc_id": "primary", "page_idx": 2},
        "span": {"full_doc_id": "primary", "page_idx": 3, "page_idx_end": 4},
        "duplicate": {"full_doc_id": "primary", "page_idx": 2, "page_idx_end": None},
        "foreign": {"full_doc_id": "other", "page_idx": 0},
        "invalid": {"full_doc_id": "primary", "page_idx": 7},
    })
    save(library, "kv_store_relation_chunks.json", {
        "A<SEP>B": {"chunk_ids": ["span", "duplicate", "foreign", "invalid", "missing"]},
        "B<SEP>C": {"chunk_ids": ["foreign"]},
    })
    graph = nx.Graph()
    graph.add_node("A", description="Entity A", file_path="private source path")
    graph.add_edge("B", "A", description="Indexed relation A–B", source_id="base", weight=1.5)
    graph.add_edge("B", "C", source_id="foreign")
    graph.add_edge("A", "Outside", source_id="span")
    nx.write_graphml(graph, library / "graph_chunk_entity_relation.graphml")

    save(retained, "kv_store_full_entities.json", {"other": {"entity_names": ["B", "C"]}})
    save(retained, "kv_store_full_relations.json", {"other": {"relation_pairs": [["B", "C"]]}})
    save(retained, "kv_store_text_chunks.json", {"legacy": {"full_doc_id": "other", "page_idx": 0}})
    retained_graph = nx.Graph()
    retained_graph.add_edge("B", "C", source_id="legacy")
    nx.write_graphml(retained_graph, retained / "graph_chunk_entity_relation.graphml")

    monkeypatch.setattr(server, "PILOT", pilot)
    with TestClient(server.app) as client:
        path = "/api/native/documents/primary/graph/viewer"
        assert client.get(path, params={"labels": "true"}).json() == ["B", "A", "C", "D"]
        response = client.get(path, params={"label": "A", "depth": 1})
        assert response.status_code == 200
        data = response.json()
        assert [node["id"] for node in data["nodes"]] == ["A", "B"]
        assert data["nodes"][0]["properties"] == {"description": "Entity A"}
        link, = data["edges"]
        assert link["properties"]["description"] == "Indexed relation A–B"
        assert link["evidence"] == [
            {"page": 3, "page_end": 3, "href": f"/api/papers/primary/pdf?revision={revision}#page=3"},
            {"page": 4, "page_end": 5, "href": f"/api/papers/primary/pdf?revision={revision}#page=4"},
        ]
        assert client.get(path, params={"label": "A", "depth": 2}).json()["edges"][1]["evidence"] == []
        assert client.get(path, params={"label": "A", "min_degree": 3}).json()["edges"] == []
        assert client.get(path, params={"label": "Outside"}).json() == {"nodes": [], "edges": []}
        assert client.get("/api/native/documents/unknown/graph/viewer").status_code == 404
        assert client.post(path, json={}).status_code == 405
        assert client.get("/api/native/documents/other/graph/viewer").json()["edges"][0]["evidence"][0]["href"] == (
            f"/api/papers/other/pdf?revision={revision}#page=1"
        )

        manifest["generation"] = 2
        save(root, "manifest.json", manifest)
        save(library, "kv_store_full_relations.json", {"primary": {"relation_pairs": []}})
        assert client.get(path).json()["edges"] == []


def test_catalog_viewer_follows_shared_entities_and_groups_published_paper_pages(tmp_path, monkeypatch):
    pilot = tmp_path / "pilot"
    root = native_library.directory(pilot)
    root.mkdir(parents=True)
    primary, retained = pilot / "primary", pilot / "retained"
    primary.mkdir()
    retained.mkdir()

    def save(directory, name, payload):
        (directory / name).write_text(json.dumps(payload), encoding="utf-8")

    manifest = {
        "generation": 1,
        "storage": primary.name,
        "retained_storage": retained.name,
        "documents": {
            "paper-a": {"index": "library", "title": "First paper", "pages": 6, "sha256": "a" * 64},
            "paper-b": {"index": "library", "title": "Second paper", "pages": 9, "sha256": "b" * 64},
            "old": {"index": "gao_adeia", "title": "Retained paper", "pages": 2, "sha256": "c" * 64},
        },
    }
    save(root, "manifest.json", manifest)
    pairs = {
        "paper-a": [("Copper", "Anneal"), ("Anneal", "Grains")],
        "paper-b": [("Anneal", "Copper"), ("Copper", "Shear")],
        "unpublished": [("Copper", "Unpublished entity")],
    }
    save(primary, "kv_store_full_entities.json", {
        doc: {"entity_names": sorted({node for edge in edges for node in edge})} for doc, edges in pairs.items()
    })
    save(primary, "kv_store_full_relations.json", {
        doc: {"relation_pairs": edges} for doc, edges in pairs.items()
    })
    save(primary, "kv_store_text_chunks.json", {
        "a": {"full_doc_id": "paper-a", "page_idx": 3},
        "a-copy": {"full_doc_id": "paper-a", "page_idx": 3},
        "b": {"full_doc_id": "paper-b", "page_idx": 6, "page_idx_end": 7},
        "invalid": {"full_doc_id": "paper-a", "page_idx": 8},
        "unpublished": {"full_doc_id": "unpublished", "page_idx": 0},
    })
    save(primary, "kv_store_relation_chunks.json", {
        "Anneal<SEP>Copper": {"chunk_ids": ["a-copy", "b", "invalid", "unpublished"]},
        "Copper<SEP>Shear": {"chunk_ids": ["a", "b"]},
    })
    graph = nx.Graph()
    graph.add_edge("Copper", "Anneal", description="Shared relationship", source_id="a")
    graph.add_edge("Anneal", "Grains", source_id="a")
    graph.add_edge("Copper", "Shear", source_id="b")
    graph.add_edge("Copper", "Unpublished entity", source_id="unpublished")
    nx.write_graphml(graph, primary / "graph_chunk_entity_relation.graphml")
    save(retained, "kv_store_full_entities.json", {"old": {"entity_names": ["Copper", "Archive"]}})
    save(retained, "kv_store_full_relations.json", {"old": {"relation_pairs": [["Copper", "Archive"]]}})
    save(retained, "kv_store_text_chunks.json", {"old-chunk": {"full_doc_id": "old", "page_idx": 0}})
    old_graph = nx.Graph()
    old_graph.add_edge("Copper", "Archive", source_id="old-chunk")
    nx.write_graphml(old_graph, retained / "graph_chunk_entity_relation.graphml")

    monkeypatch.setattr(server, "PILOT", pilot)
    path = "/api/native/graph/viewer"
    with TestClient(server.app) as client:
        overview = client.get(path).json()
        assert {node["id"] for node in overview["nodes"]} == {
            "library:Copper", "library:Anneal", "library:Grains", "library:Shear",
            "gao_adeia:Copper", "gao_adeia:Archive",
        }
        labels = client.get(path, params={"labels": "true", "q": "cop"}).json()
        assert [row["id"] for row in labels] == ["library:Copper", "gao_adeia:Copper"]
        search = client.get(path, params={"label": "library:Grains", "depth": 3}).json()
        assert search["nodes"][0]["id"] == "library:Grains"
        edges = {(edge["source"], edge["target"]): edge for edge in search["edges"]}
        shared = edges["library:Anneal", "library:Copper"]
        assert shared["properties"] == {"description": "Shared relationship"}
        assert shared["evidence"] == [
            {"doc_id": "paper-a", "title": "First paper", "page": 4, "page_end": 4,
             "href": f"/api/papers/paper-a/pdf?revision={'a'*64}#page=4"},
            {"doc_id": "paper-b", "title": "Second paper", "page": 7, "page_end": 8,
             "href": f"/api/papers/paper-b/pdf?revision={'b'*64}#page=7"},
        ]
        assert [row["doc_id"] for row in edges["library:Copper", "library:Shear"]["evidence"]] == ["paper-b"]
        filtered = client.get(path, params={"doc": "paper-a", "label": "library:Copper"}).json()
        assert "library:Shear" not in {node["id"] for node in filtered["nodes"]}
        assert all(row["doc_id"] == "paper-a" for edge in filtered["edges"] for row in edge["evidence"])
        assert client.get(path, params={"doc": "unpublished"}).status_code == 404
        assert client.post(path, json={}).status_code == 405

        # The new generation can reuse a storage slot, so its cache key must include the manifest version.
        manifest["generation"] += 1
        manifest["documents"].pop("paper-b")
        save(root, "manifest.json", manifest)
        updated = client.get(path, params={"label": "library:Copper"}).json()
        assert "library:Shear" not in {node["id"] for node in updated["nodes"]}
        assert all(row["doc_id"] == "paper-a" for edge in updated["edges"] for row in edge["evidence"])
