"""Run RAG-Anything's mix query on a generation-pinned private reader."""
from __future__ import annotations

import asyncio
import atexit
import logging
import shutil
import tempfile
import threading
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from kg_pilot import native_library, native_query_cache, qa
from kg_pilot.native_query_index import project
from kg_pilot.pipeline import read_json


QUERY_ENGINE = "RAGAnything/LightRAG.aquery_llm/mix"


def source_chunks(data, locators, by_chunk, crop_digests):
    """Resolve only provenance returned by this retrieval against its scoped projection."""
    direct = {}
    for ref in data.get("references", []):
        record = locators.get(ref["file_path"])
        if record:
            direct[record[3]] = str(ref["reference_id"])
    support = {}
    for row in (*data.get("relationships", []), *data.get("entities", [])):
        origins = dict.fromkeys(cid for cid in row.get("source_id", "").split("<SEP>") if cid in by_chunk)
        for cid in origins:
            # A relation backed by one original chunk identifies its page more
            # precisely than a general entity aggregated from dozens of chunks.
            support[cid] = support.get(cid, 0) + 1 / len(origins)
    graph_pages = set()
    graph = []
    for cid in sorted(support, key=support.get, reverse=True):
        doc, start, end, _ = by_chunk[cid]
        pages = {(doc, page) for page in range(start, end + 1)}
        if len(pages | graph_pages) <= 6:
            graph_pages.update(pages)
            graph.append(cid)
    # Reserve early image slots for both the framework's direct references and
    # the source chunks behind its graph results. Preserve each list's order.
    from itertools import zip_longest
    ordered = dict.fromkeys(cid for pair in zip_longest(graph, direct) for cid in pair if cid)
    return [dict(location=by_chunk[cid], reference=direct.get(cid), graph=cid in support,
                 crop=crop_digests.get(cid)) for cid in ordered]


class NativeProjection:
    def __init__(self):
        self.resources = AsyncExitStack()
        self.active = 0
        self.full = False
        self.loading = None

    async def open(self, pilot, manifest, documents):
        from lightrag import LightRAG
        from lightrag.utils import EmbeddingFunc
        from raganything import RAGAnything, RAGAnythingConfig

        logging.getLogger("lightrag").setLevel(logging.WARNING)
        async with AsyncExitStack() as stack:
            self.full = documents == manifest["documents"]
            root = (native_query_cache.full_workspace(pilot) if self.full
                    else Path(tempfile.mkdtemp(prefix="kg-native-query-")))
            stack.callback(shutil.rmtree, root, ignore_errors=True)
            workspace = root.name
            working = root / workspace
            working.mkdir()
            if self.full:
                self.locators, self.crop_digests = await asyncio.to_thread(
                    native_query_cache.attach_full, pilot, manifest, working, project)
            else:
                self.crop_digests = {}
                self.locators = await asyncio.to_thread(project, pilot, manifest, documents, working, crop_digests=self.crop_digests)
            self.by_chunk = {row[3]: row for row in self.locators.values()}
            current = read_json(native_library.directory(pilot) / "manifest.json")
            if native_query_cache.version(current) != native_query_cache.version(manifest):
                raise qa.QAError("构建查询副本期间索引已发布新版本，请重试。")
            def encode(texts):
                with qa._QUERY_LOCK:
                    return qa.retrieval_model().encode(texts, normalize_embeddings=True, show_progress_bar=False)

            async def embed(texts, **kwargs):
                return await asyncio.to_thread(encode, texts)

            async def require_channel(*args, **kwargs):
                raise RuntimeError("Native queries require the selected per-request model")

            engine = LightRAG(working_dir=str(root), workspace=workspace,
                              embedding_func=EmbeddingFunc(embedding_dim=1024, max_token_size=512,
                                  model_name="BAAI/bge-m3", func=embed),
                              llm_model_func=require_channel, enable_llm_cache=False,
                              enable_llm_cache_for_entity_extract=False, tiktoken_model_name="gpt-4o",
                              cosine_better_than_threshold=0.20, addon_params={"language": "Chinese"})
            async def shutdown():
                # JsonKVStorage keeps namespace data process-wide. Release the
                # private projection before switching generation or paper scope.
                try:
                    await engine.text_chunks.drop()
                finally:
                    await engine.finalize_storages()

            stack.push_async_callback(shutdown)
            await engine.initialize_storages()
            self.app = RAGAnything(lightrag=engine, config=RAGAnythingConfig(working_dir=str(root)))
            atexit.unregister(self.app.close)
            self.resources = stack.pop_all()


class NativeReader:
    def __init__(self):
        self.projections = OrderedDict()
        self.projection_lock = asyncio.Lock()
        self.full_key = None
        self.preloads = {}
        self.start_lock = threading.Lock()
        self.ready = Future()
        self.thread = None

    def _run(self):
        # LightRAG's shared storage owns asyncio locks. Keep every projection on one loop.
        with asyncio.Runner() as runner:
            loop = runner.get_loop()
            self.ready.set_result(loop)
            loop.run_forever()
            runner.run(self._close_projections())

    async def _close_projections(self):
        while self.projections:
            _, projection = self.projections.popitem()
            if projection.loading is not None:
                await asyncio.gather(projection.loading, return_exceptions=True)
            await projection.resources.aclose()

    def close(self):
        if self.thread is not None and self.thread.is_alive():
            loop = self.ready.result()
            loop.call_soon_threadsafe(loop.stop)
            self.thread.join()

    def _submit(self, coroutine):
        with self.start_lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="native-query", daemon=True)
                self.thread.start()
        return asyncio.run_coroutine_threadsafe(coroutine, self.ready.result()).result()

    async def _open(self, key, projection, pilot, manifest, documents):
        # Building a scoped graph rereads the big published stores. Give the
        # startup model load first use of memory and disk; hot hits never wait.
        preload = self.preloads.get(key[:2])
        if preload is not None and documents != manifest["documents"]:
            await asyncio.gather(asyncio.shield(preload), return_exceptions=True)
        async with self.projection_lock:
            await projection.open(pilot, manifest, documents)
            if projection.full:
                self.full_key = key

    @asynccontextmanager
    async def _borrow(self, pilot, manifest, documents):
        key = (pilot.resolve(), native_query_cache.version(manifest), tuple(sorted(documents)))
        # Reserve this exact scope before awaiting a load. A request arriving
        # during preloading can join it even if a single-paper load is queued.
        projection = self.projections.get(key)
        if projection is None:
            projection = self.projections[key] = NativeProjection()
            projection.loading = asyncio.create_task(self._open(key, projection, pilot, manifest, documents))
        self.projections.move_to_end(key)
        projection.active += 1
        try:
            if projection.loading is not None:
                try:
                    await asyncio.shield(projection.loading)
                except Exception:
                    if self.projections.get(key) is projection:
                        del self.projections[key]
                    raise
                projection.loading = None
            yield projection
        finally:
            projection.active -= 1
            idle = [k for k, v in self.projections.items() if not v.active and k != self.full_key
                    and (v.loading is None or v.loading.done())]
            scoped = [k for k in idle if not self.projections[k].full]
            obsolete = [k for k in idle if self.projections[k].full]
            stale = [self.projections.pop(k) for k in obsolete + scoped[:-1]]
            for old in stale:
                await old.resources.aclose()

    def preload(self, pilot):
        manifest = read_json(native_library.directory(pilot) / "manifest.json")
        if not manifest.get("documents"):
            return
        def load_model():
            with qa._QUERY_LOCK:
                qa.retrieval_model()

        async def load():
            async with self._borrow(pilot, manifest, manifest["documents"]):
                await asyncio.to_thread(load_model)

        async def prepare():
            key = (pilot.resolve(), native_query_cache.version(manifest))
            pending = self.preloads.get(key)
            if pending is None:
                pending = self.preloads[key] = asyncio.create_task(load())
            try:
                await asyncio.shield(pending)
            finally:
                if pending.done() and self.preloads.get(key) is pending:
                    del self.preloads[key]
        self._submit(prepare())

    def query(self, pilot, manifest, documents, question, history, complete, instruction):
        from lightrag import QueryParam
        from lightrag.prompt import PROMPTS

        async def execute():
            async with self._borrow(pilot, manifest, documents) as projection:
                async def model(prompt, system_prompt=None, history_messages=None, **kwargs):
                    return await asyncio.to_thread(complete, prompt, system_prompt, history_messages or [], projection.locators)
                # The string-only aquery wrapper discards source_id. Ask its
                # native engine for both original context and provenance in one pass.
                param = QueryParam(mode="mix", model_func=model, only_need_context=True, enable_rerank=False,
                                   conversation_history=history, top_k=16, chunk_top_k=14, max_total_tokens=5600,
                                   max_entity_tokens=850, max_relation_tokens=850)
                result = await projection.app.lightrag.aquery_llm(question, param, system_prompt=instruction)
                context = result.get("llm_response", {}).get("content")
                if context == PROMPTS["fail_response"]:
                    return context
                if result.get("status") != "success" or not context:
                    raise qa.QAError("框架未能完成原生检索，请检查索引与模型连接。")
                sources = source_chunks(result["data"], projection.locators, projection.by_chunk, projection.crop_digests)
                return await asyncio.to_thread(complete, question, instruction.format(context_data=context), history,
                                               projection.locators, native_sources=sources)
        return self._submit(execute())


reader = NativeReader()
atexit.register(reader.close)
