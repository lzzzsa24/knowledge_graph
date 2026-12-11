import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from kg_pilot import native_library, native_query, native_query_cache as cache


def test_disk_snapshot_reuse_isolation_and_failed_publication(tmp_path):
    manifest = {"generation": 1, "storage": "one", "documents": {"A": {"chunks": 1}}}
    path = native_library.directory(tmp_path) / "manifest.json"
    native_library.save(path, manifest)
    builds = []

    def builder(pilot, manifest, documents, stage, *, crop_digests):
        builds.append(manifest["generation"])
        for name in cache.FILES:
            (stage / name).write_bytes(b"source")
        crop_digests["C"] = "crop"
        return {"ref": ["A", 1, 1, "C"]}

    def attach(name, build=builder):
        working = tmp_path / name
        working.mkdir()
        return cache.attach_full(tmp_path, manifest, working, build)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attach, ["one", "two"]))
    assert results[0] == results[1] and builds == [1]
    (tmp_path / "one" / cache.FILES[0]).write_bytes(b"{}")
    assert (tmp_path / "two" / cache.FILES[0]).read_bytes() == b"source"

    manifest["generation"] = 2
    native_library.save(path, manifest)
    def broken(*args, **kwargs):
        raise OSError("interrupted build")
    with pytest.raises(OSError, match="interrupted build"):
        attach("failed", broken)
    assert len(list(cache.directory(tmp_path).glob("full-v1-*"))) == 1
    assert attach("new") == results[0]
    assert builds == [1, 2]
    assert (tmp_path / "one" / cache.FILES[1]).read_bytes() == b"source"
    assert len(list(cache.directory(tmp_path).glob("full-v1-*"))) == 1
    snapshot, = cache.directory(tmp_path).glob("full-v1-*")
    (snapshot / "sources.json").write_text("{}", encoding="utf8")
    assert attach("recovered") == results[0] and builds == [1, 2, 2]


def test_reader_keeps_full_scope_during_and_after_single_paper_load(monkeypatch,tmp_path):
    opened = []
    async def run():
        reader = native_query.NativeReader()
        manifest = {"generation": 1, "documents": {"A": {}, "B": {}}}
        loading, resume = asyncio.Event(), asyncio.Event()
        async def load(self, pilot, record, docs):
            self.full = docs == record["documents"]
            opened.append((record["generation"], tuple(docs)))
            if len(opened) == 2:
                loading.set()
                await resume.wait()
        monkeypatch.setattr(native_query.NativeProjection, "open", load)
        async def use(docs):
            async with reader._borrow(tmp_path, manifest, docs) as projection:
                return projection
        full = await use(manifest["documents"])
        scoped = asyncio.create_task(use({"A": {}}))
        await loading.wait()
        assert await asyncio.wait_for(use(manifest["documents"]), .5) is full
        resume.set()
        await scoped
        await use({"B": {}})
        assert await use(manifest["documents"]) is full
        assert len(reader.projections) == 2 and len(opened) == 3
        manifest["generation"] = 2
        assert await use(manifest["documents"]) is not full
        await reader._close_projections()
    asyncio.run(run())


def test_keyword_cache_deduplicates_valid_model_inputs_only(tmp_path):
    calls = []
    def generate():
        calls.append(1)
        return '{"high_level_keywords":["surface"],"low_level_keywords":["CMP"]}'
    def lookup(_):
        return cache.keywords(tmp_path, ["subscription", "sol"], ["CMP"], generate)
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lookup, range(2))
    assert len(calls) == 1 and sorted([first[1], second[1]]) == [False, True]
    assert json.loads(first[0]) == json.loads(second[0])
    assert not cache.keywords(tmp_path, ["api","other"], ["CMP"], generate)[1]
    assert not cache.keywords(tmp_path, ["subscription","sol"], ["CMP (wafer B)"], generate)[1]
    assert not cache.keywords(tmp_path, [], ["x"], lambda: "{}")[1]
    assert not cache.keywords(tmp_path, [], ["x"], generate)[1]
    assert cache.keywords(tmp_path, [], ["x"], generate)[1]


def test_preload_delays_only_new_scoped_builds(monkeypatch, tmp_path):
    reader = native_query.NativeReader()
    manifest = {"generation": 1, "documents": {"A": {}, "B": {}}}
    native_library.save(native_library.directory(tmp_path) / "manifest.json", manifest)
    model_loading, release_model, scoped_requested = (threading.Event() for _ in range(3))
    scopes = []
    def model():
        model_loading.set()
        assert release_model.wait(5)
    async def open_scope(self, pilot, record, docs):
        self.full = docs == record["documents"]
        scopes.append(tuple(docs))
    async def borrow(docs):
        if len(docs) == 1:
            scoped_requested.set()
        async with reader._borrow(tmp_path, manifest, docs) as p:
            return p.full
    monkeypatch.setattr(native_query.qa, "retrieval_model", model)
    monkeypatch.setattr(native_query.NativeProjection, "open", open_scope)
    try:
        with ThreadPoolExecutor(2) as pool:
            preload = pool.submit(reader.preload, tmp_path)
            try:
                assert model_loading.wait(4)
                scoped = pool.submit(reader._submit, borrow({"A": {}}))
                assert scoped_requested.wait(4)
                assert reader._submit(borrow(manifest["documents"]))
                assert scopes == [("A", "B")]
            finally:
                release_model.set()
            preload.result(timeout=4)
            assert not scoped.result(timeout=4)
            assert scopes == [("A", "B"), ("A",)]
    finally:
        reader.close()


def test_web_preloads_initial_and_new_published_version(tmp_path, monkeypatch):
    import time
    from fastapi.testclient import TestClient
    from web import server

    monkeypatch.delenv("KG_NATIVE_PRELOAD", raising=False)
    monkeypatch.setattr(server, "PILOT", tmp_path)
    path = native_library.directory(tmp_path) / "manifest.json"
    native_library.save(path, {"generation": 1})
    calls = []
    monkeypatch.setattr(native_query.reader, "preload", lambda _: calls.append(json.loads(path.read_text())["generation"]))
    def wait_for(generation):
        deadline = time.monotonic() + 9
        while time.monotonic() < deadline:
            if calls and calls[-1] == generation and server.app.state.native_preload == "ready":
                return
            time.sleep(.05)
        pytest.fail(f"Generation {generation} did not preload")
    with TestClient(server.app):
        wait_for(1)
        native_library.save(path, {"generation": 20})
        wait_for(20)
    assert calls == [1, 20]
