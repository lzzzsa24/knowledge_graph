import json

import numpy as np
import pytest
from nano_vectordb import dbs

from kg_pilot import native_vector_storage as storage


def test_streaming_can_read_and_write_unchanged_nano_format(tmp_path, monkeypatch):
    path = tmp_path / "vdb_relationships.json"
    monkeypatch.setattr(storage, "READ_SIZE", 19)
    monkeypatch.setattr(storage, "ENCODE_SIZE", 21)
    original = dbs.NanoVectorDB(3, storage_file=str(path))
    records = [
        {"__id__": "first", "__vector__": np.array([2, 3, -1], np.float32), "content": '键合"图'},
        {"__id__": "second", "__vector__": np.array([1, 2, 3], np.float32), "content": "é\n" * 80},
    ]
    original.upsert(records)
    original.store_additional_data(values=[1, False, "Ω"])
    original.save()

    streamed = storage.StreamingNanoVectorDB(3, storage_file=str(path))
    baseline = dbs.NanoVectorDB(3, storage_file=str(path))
    np.testing.assert_array_equal(streamed._NanoVectorDB__storage["matrix"],
                                  baseline._NanoVectorDB__storage["matrix"])
    query = np.array([1, 1, 2], np.float32)
    assert streamed.query(query) == baseline.query(query)
    assert streamed.get_additional_data() == baseline.get_additional_data()

    baseline.save()
    expected = path.read_bytes()
    streamed.save()
    assert path.read_bytes() == expected
    streamed.upsert([{"__id__": "first", "__vector__": np.array([3, 4, 5], np.float32)}])
    streamed.delete(["second"])
    streamed.save()
    assert len(dbs.NanoVectorDB(3, storage_file=str(path))) == 1


def test_empty_and_reordered_legacy_files_round_trip(tmp_path):
    path = tmp_path / "vdb.json"
    storage.StreamingNanoVectorDB(2, storage_file=str(path)).save()
    assert len(dbs.NanoVectorDB(2, storage_file=str(path))) == 0
    assert len(storage.StreamingNanoVectorDB(2, storage_file=str(path))) == 0
    contents = json.loads(path.read_text(encoding="utf-8"))
    matrix = contents.pop("matrix")
    path.write_text(json.dumps({"matrix": matrix, **contents}), encoding="utf-8")
    assert len(storage.StreamingNanoVectorDB(2, storage_file=str(path))) == 0


def test_malformed_matrix_and_interrupted_save_keep_previous_bytes(tmp_path, monkeypatch):
    path = tmp_path / "vdb.json"
    path.write_text('{"embedding_dim": 2, "data": [], "matrix": "YQ=="}', encoding="utf-8")
    with pytest.raises(ValueError, match="matrix"):
        storage.StreamingNanoVectorDB(2, storage_file=str(path))

    original_path = tmp_path / "valid.json"
    index = storage.StreamingNanoVectorDB(2, storage_file=str(original_path))
    index.save()
    original = original_path.read_bytes()

    def fail_replace(source, target):
        raise OSError("simulated interruption")

    monkeypatch.setattr(storage.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated interruption"):
        index.save()
    assert original_path.read_bytes() == original
    assert list(tmp_path.glob("valid.json.*.tmp")) == []


def test_adapter_restores_light_rag_binding_after_error():
    from lightrag.kg import nano_vector_db_impl

    original = nano_vector_db_impl.NanoVectorDB
    with pytest.raises(RuntimeError, match="interrupted"):
        with storage.streaming_vector_storage():
            assert nano_vector_db_impl.NanoVectorDB is storage.StreamingNanoVectorDB
            raise RuntimeError("interrupted")
    assert nano_vector_db_impl.NanoVectorDB is original


def test_buffered_relations_preserve_order_and_vector_values_through_save(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "ENCODE_SIZE", 36)
    stock_path = tmp_path / "stock.json"
    buffer_path = tmp_path / "vdb_relationships.json"
    stock = dbs.NanoVectorDB(3, storage_file=str(stock_path))

    def row(key, vector):
        return {"__id__": key, "__vector__": np.asarray(vector, dtype=np.float32), "content": key}

    stock.upsert([row(key, [i + 1, 2, 3]) for i, key in enumerate("abcdef")])
    stock.save()
    buffer_path.write_bytes(stock_path.read_bytes())
    stock = dbs.NanoVectorDB(3, storage_file=str(stock_path))
    buffered = storage.BufferedRelationVectorDB(3, storage_file=str(buffer_path))
    operations = [
        ("delete", ["missing", "b"]),
        ("upsert", [("b", [3, 5, 7]), ("i", [7, 8, 9])]),
        ("delete", ["i", "nonexistent"]),
        ("upsert", [("d", [4, 4, 2]), ("i", [1, -2, 3]), ("a", [8, 7, 2])]),
    ]
    reports = []
    for method, entries in operations:
        argument = [row(key, vector) for key, vector in entries] if method == "upsert" else entries
        reports.append(getattr(stock, method)(argument))
    stock.save()

    def reject_full_copy(*_, **__):
        raise AssertionError("Single relation update tried to copy the matrix")

    with monkeypatch.context() as guard:
        guard.setattr(storage.np, "vstack", reject_full_copy)
        guard.setattr(storage.np, "delete", reject_full_copy)
        for (method, entries), report in zip(operations, reports):
            argument = [row(key, vector) for key, vector in entries] if method == "upsert" else entries
            assert getattr(buffered, method)(argument) == report
        assert buffered.get(["i", "d", "a", "removed", "a"]) == stock.get(["i", "d", "a", "removed", "a"])
        buffered.save()
    assert buffer_path.read_bytes() == stock_path.read_bytes()
    lookup = np.asarray([1, 2, 3], dtype=np.float32)
    assert buffered.query(lookup, 6) == stock.query(lookup, 6)
    assert len(buffered) == len(stock)

    # Subsequent saves can carry another delta without changing the persisted
    # order or retaining rows which were deleted after the first save.
    for index in (stock, buffered):
        index.delete(["e", "b"])
        index.upsert([row("b", [9, 5, 3])])
        index.save()
    assert buffer_path.read_bytes() == stock_path.read_bytes()


