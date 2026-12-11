"""Reusable artifacts for the read-only native query path."""
import hashlib
import json
import os
from contextlib import ExitStack
from pathlib import Path
import re
import shutil
import tempfile

import psutil

from kg_pilot import native_library
from kg_pilot.ingestion import file_lock
from kg_pilot.pipeline import read_json


FILES = ("kv_store_text_chunks.json", "graph_chunk_entity_relation.graphml",
         "vdb_chunks.json", "vdb_entities.json", "vdb_relationships.json")


def directory(pilot):
    return native_library.directory(pilot) / "query-cache"


def digest(data):
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def version(manifest):
    return digest({k: manifest.get(k) for k in
                   ("generation", "storage", "storage_sha256", "retained_storage", "documents")})


def full_workspace(pilot):
    cache = directory(pilot)
    cache.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"reader-{os.getpid()}-", dir=cache))


def attach_full(pilot, manifest, working, builder):
    cache = directory(pilot)
    signature = version(manifest)
    snapshot = cache / ("full-v1-" + signature)
    with file_lock(cache / "snapshot.lock", timeout=900):
        def check_current():
            if version(read_json(native_library.directory(pilot) / "manifest.json")) != signature:
                raise RuntimeError("准备查询副本期间索引版本发生变化，请重试。")

        check_current()
        meta = None
        if snapshot.is_dir():
            try:
                candidate = read_json(snapshot / "sources.json")
                if (candidate["version"] == signature and isinstance(candidate["crops"], dict)
                    and isinstance(candidate["locators"], dict)
                    and len(candidate["locators"]) == sum(r["chunks"] for r in manifest["documents"].values())
                    and all((snapshot / name).stat().st_size == candidate["sizes"][name] for name in FILES)):
                    meta = candidate
            except (OSError, ValueError, KeyError, TypeError):
                pass
        if meta is None:
            with tempfile.TemporaryDirectory(dir=cache, prefix="building-") as stage:
                staged = Path(stage) / "snapshot"
                staged.mkdir()
                crops = {}
                locators = builder(pilot, manifest, manifest["documents"], staged, crop_digests=crops)
                meta = dict(version=signature, locators=locators, crops=crops,
                            sizes={name: (staged / name).stat().st_size for name in FILES})
                native_library.save(staged / "sources.json", meta)
                check_current()
                if snapshot.exists():
                    shutil.rmtree(snapshot)
                staged.rename(snapshot)
        for name in FILES:
            source = snapshot / name
            # LightRAG clears its private JSON text store on close. Only its
            # read-only graph and vector stores can share physical files.
            if name != "kv_store_text_chunks.json":
                try:
                    os.link(source, working / name)
                    continue
                except OSError:
                    pass
            shutil.copyfile(source, working / name)
        for old in cache.iterdir():
            reader = re.fullmatch(r"reader-(\d+)-[a-z0-9_]+", old.name)
            stale_reader = reader and not psutil.pid_exists(int(reader[1]))
            stale_snapshot = re.fullmatch(r"full-v1-[a-f0-9]{64}", old.name) and old != snapshot
            if stale_reader or stale_snapshot or re.fullmatch(r"building-[a-z0-9_]+", old.name):
                shutil.rmtree(old, ignore_errors=True)
    return meta["locators"], meta["crops"]


def keyword_directory(pilot):
    return directory(pilot) / "keywords-v1"


def keywords(pilot, provider, messages, generate):
    """Cache only successful keyword extraction for the exact model input."""
    key = digest([provider, messages])
    folder = keyword_directory(pilot) / key[:2]
    path = folder / (key + ".json")

    def valid(data):
        if not isinstance(data, dict):
            return False
        groups = [data.get(k, []) for k in ("high_level_keywords", "low_level_keywords")]
        return all(isinstance(g, list) and all(isinstance(s, str) and s.strip() for s in g)
                   for g in groups) and any(groups)

    with ExitStack() as stack:
        try:
            stack.enter_context(file_lock(folder / (key + ".lock"), timeout=650))
        except OSError:
            return generate(), False
        if path.is_file():
            try:
                data = read_json(path)
                if valid(data):
                    return json.dumps(data, ensure_ascii=False), True
            except (OSError, ValueError):
                pass
        raw = generate()
        # Use the installed LightRAG extractor's parser and optional lists.
        import json_repair
        from lightrag.utils import remove_think_tags
        try:
            data = json_repair.loads(remove_think_tags(raw))
        except ValueError:
            return raw, False
        if valid(data):
            try:
                native_library.save(path, {k: data.get(k, []) for k in ("high_level_keywords", "low_level_keywords")})
            except OSError:
                pass  # An unavailable cache must not discard the generated keywords.
        return raw, False
