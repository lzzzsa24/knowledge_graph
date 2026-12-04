"""Bound temporary allocations when the native writer opens and saves NanoVectorDB."""
import base64
from contextlib import contextmanager
from itertools import islice
import json
import os
from pathlib import Path
import re
import tempfile

import numpy as np
from nano_vectordb import dbs


READ_SIZE = 1024 * 1024
ENCODE_SIZE = 3 * READ_SIZE
MAX_METADATA_VALUE = 64 * READ_SIZE
WHITESPACE = re.compile(r"[ \t\r\n]*")


class _LegacyLayout(ValueError):
    """A valid JSON representation outside the layout emitted by NanoVectorDB."""


class _IndexReader:
    def __init__(self, stream):
        self.stream = stream
        self.buffer = ""
        self.offset = 0
        self.decoder = json.JSONDecoder()

    def _refill(self):
        self.buffer = self.buffer[self.offset:]
        self.offset = 0
        chunk = self.stream.read(READ_SIZE)
        self.buffer += chunk
        return bool(chunk)

    def peek(self):
        while True:
            while self.offset < len(self.buffer):
                char = self.buffer[self.offset]
                if char not in " \t\r\n":
                    return char
                self.offset += 1
            if not self._refill():
                return ""

    def take(self, char):
        if self.peek() != char:
            raise ValueError(f"Expected {char!r} in NanoVectorDB index")
        self.offset += 1

    def value(self):
        self.peek()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer, self.offset)
            except json.JSONDecodeError:
                if len(self.buffer) - self.offset >= MAX_METADATA_VALUE or not self._refill():
                    raise
            else:
                # A number may end at the read boundary or have an exponent in
                # the next block. Require its following structural delimiter.
                end = WHITESPACE.match(self.buffer, end).end()
                suffix = self.buffer[end:end + 1]
                if suffix and suffix in ",:]}":
                    self.offset = end
                    return value
                partial_number = type(value) in (int, float) and suffix in (".", "e", "E")
                if ((suffix and not partial_number) or len(self.buffer) - self.offset >= MAX_METADATA_VALUE
                        or not self._refill()):
                    raise ValueError("Incomplete scalar or missing delimiter in NanoVectorDB index")

    def members(self, opening, closing):
        self.take(opening)
        if self.peek() != closing:
            yield
            while self.peek() == ",":
                self.take(",")
                yield
        self.take(closing)

    def matrix_chunks(self):
        self.take('"')
        while True:
            end = self.buffer.find('"', self.offset)
            if end >= 0:
                yield self.buffer[self.offset:end]
                self.offset = end + 1
                return
            yield self.buffer[self.offset:]
            self.offset = len(self.buffer)
            if not self._refill():
                raise ValueError("Unterminated NanoVectorDB matrix")


def _read_matrix(reader, count, dimension):
    matrix = np.empty((count, dimension), dtype=dbs.Float)
    target = memoryview(matrix.reshape(-1)).cast("B")
    written = 0
    padding = False
    carry = ""
    for chunk in reader.matrix_chunks():
        if not chunk:
            continue
        if "\\" in chunk:
            raise _LegacyLayout("Escaped base64 matrix")
        if padding:
            raise ValueError("Extra data after NanoVectorDB matrix padding")
        block = carry + chunk
        end = len(block) - len(block) % 4
        carry = block[end:]
        encoded = block[:end]
        padding = "=" in encoded
        decoded = base64.b64decode(encoded, validate=True)
        stop = written + len(decoded)
        if stop > len(target):
            raise ValueError("NanoVectorDB matrix contains more bytes than expected")
        target[written:stop] = decoded
        written = stop
    if carry or written != len(target):
        raise ValueError("NanoVectorDB matrix length differs from record count")
    return matrix


def _read_index(path, expected_dimension):
    with path.open(encoding="utf-8") as stream:
        reader = _IndexReader(stream)
        storage = {}
        for _ in reader.members("{", "}"):
            key = reader.value()
            reader.take(":")
            if key == "data":
                storage[key] = [reader.value() for _ in reader.members("[", "]")]
            elif key == "matrix":
                if "embedding_dim" not in storage or "data" not in storage:
                    raise _LegacyLayout("NanoVectorDB matrix precedes metadata")
                if storage["embedding_dim"] != expected_dimension:
                    raise ValueError("NanoVectorDB embedding dimension changed")
                storage[key] = _read_matrix(reader, len(storage["data"]), expected_dimension)
            else:
                storage[key] = reader.value()
        if reader.peek():
            raise ValueError("Unexpected data after NanoVectorDB index")
    return storage


class StreamingNanoVectorDB(dbs.NanoVectorDB):
    def __post_init__(self):
        path = Path(self.storage_file)
        try:
            storage = _read_index(path, self.embedding_dim)
        except FileNotFoundError:
            storage = {"embedding_dim": self.embedding_dim, "data": [],
                       "matrix": np.empty((0, self.embedding_dim), dtype=dbs.Float)}
        except _LegacyLayout:
            storage = dbs.load_storage(path)
        matrix = storage["matrix"]
        if storage["embedding_dim"] != self.embedding_dim or len(matrix) != len(storage["data"]):
            raise ValueError("NanoVectorDB storage shape does not match its metadata")
        if self.metric != "cosine":
            raise ValueError(f"Unsupported NanoVectorDB metric: {self.metric}")
        self.usable_metrics = {"cosine": self._cosine_query}
        # Keep the upstream reduction and float32 rounding, but normalize in
        # batches so the array of squares and the result only span a few MiB.
        if not matrix.flags.writeable:
            matrix = matrix.copy()
        step = max(1, READ_SIZE // (self.embedding_dim * matrix.itemsize))
        for start in range(0, len(matrix), step):
            rows = matrix[start:start + step]
            rows[:] = dbs.normalize(rows)
        storage["matrix"] = matrix
        self._NanoVectorDB__storage = storage

    def _encoded_matrix(self):
        matrix = self._NanoVectorDB__storage["matrix"]
        raw = memoryview(np.ascontiguousarray(matrix).reshape(-1)).cast("B")
        for start in range(0, len(raw), ENCODE_SIZE):
            yield base64.b64encode(raw[start:start + ENCODE_SIZE])

    def save(self):
        storage = self._NanoVectorDB__storage
        path = Path(self.storage_file)
        temp = None
        try:
            with tempfile.NamedTemporaryFile("wb", dir=path.parent, prefix=path.name + ".",
                                             suffix=".tmp", delete=False) as stream:
                temp = Path(stream.name)
                stream.write(b"{")
                for i, (key, value) in enumerate(storage.items()):
                    if i:
                        stream.write(b", ")
                    stream.write(json.dumps(key).encode("utf-8") + b": ")
                    if key == "matrix":
                        stream.write(b'"')
                        for block in self._encoded_matrix():
                            stream.write(block)
                        stream.write(b'"')
                    elif key == "data":
                        stream.write(b"[")
                        for row_number, row in enumerate(value):
                            if row_number:
                                stream.write(b", ")
                            stream.write(json.dumps(row, ensure_ascii=False).encode("utf-8"))
                        stream.write(b"]")
                    else:
                        for chunk in json.JSONEncoder(ensure_ascii=False).iterencode(value):
                            stream.write(chunk.encode("utf-8"))
                stream.write(b"}")
            os.replace(temp, path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)


class BufferedRelationVectorDB(StreamingNanoVectorDB):
    """Update relations by ID and stream their live rows at a save boundary."""

    def __post_init__(self):
        super().__post_init__()
        storage = self._NanoVectorDB__storage
        self._records = {row[dbs.f_ID]: row for row in storage["data"]}
        if len(self._records) != len(storage["data"]):
            raise ValueError("Duplicate IDs in the relation vector index")
        self._positions = {key: (index, None) for index, key in enumerate(self._records)}
        self._next_position = len(self._records)
        self._dirty = not Path(self.storage_file).is_file()
        # LightRAG's relation lookups can inspect the current metadata.
        storage["data"] = self._records.values()

    def __len__(self):
        return len(self._records)

    def delete(self, ids):
        for key in ids:
            if key in self._positions:
                del self._records[key]
                del self._positions[key]
                self._dirty = True

    def upsert(self, datas):
        indexed = {}
        for row in datas:
            vector = row[dbs.f_VECTOR]
            key = row[dbs.f_ID] if dbs.f_ID in row else dbs.hash_ndarray(vector)
            indexed[key] = row
        updates = sorted((key for key in indexed if key in self._positions),
                         key=lambda key: self._positions[key][0])
        inserts = [key for key in indexed if key not in self._positions]
        prepared = {}
        for key, row in indexed.items():
            vector = row[dbs.f_VECTOR]
            if vector.shape != (self.embedding_dim,):
                raise ValueError("Invalid relation vector dimensions")
            record = {name: value for name, value in row.items() if name != dbs.f_VECTOR}
            record[dbs.f_ID] = key
            prepared[key] = (record, dbs.normalize(vector).astype(dbs.Float, copy=False))
        for key, (record, vector) in prepared.items():
            if key not in self._positions:
                position = self._next_position
                self._next_position += 1
            else:
                position = self._positions[key][0]
            self._records[key] = record
            self._positions[key] = (position, vector)
            self._dirty = True
        return {"update": updates, "insert": inserts}

    def get(self, ids):
        keys = (key for key in dict.fromkeys(ids) if key in self._positions)
        ordered = sorted(keys, key=lambda key: self._positions[key][0])
        return [self._records[key] for key in ordered]

    def _matrix_blocks(self, keys):
        base = self._NanoVectorDB__storage["matrix"]
        # All but the final block must encode without Base64 padding.
        row_bytes = self.embedding_dim * base.itemsize
        block_rows = 3 * max(1, ENCODE_SIZE // (3 * row_bytes))
        rows = (base[position] if vector is None else vector
                for position, vector in (self._positions[key] for key in keys))
        while block := list(islice(rows, block_rows)):
            yield np.stack(block)

    def _encoded_matrix(self):
        for block in self._matrix_blocks(self._records):
            yield base64.b64encode(memoryview(block).cast("B"))

    def store_additional_data(self, **kwargs):
        super().store_additional_data(**kwargs)
        self._dirty = True

    def save(self):
        if self._dirty or not Path(self.storage_file).is_file():
            super().save()
            self._dirty = False

    def _cosine_query(self, query, top_k, better_than_threshold, filter_lambda=None):
        query = dbs.normalize(query)
        keys = [key for key, row in self._records.items() if filter_lambda is None or filter_lambda(row)]
        if not keys:
            return []
        scores = np.concatenate([np.dot(block, query) for block in self._matrix_blocks(keys)])
        matches = []
        for index in np.argsort(scores)[-top_k:][::-1]:
            if better_than_threshold is not None and scores[index] < better_than_threshold:
                break
            matches.append({**self._records[keys[index]], dbs.f_METRICS: scores[index]})
        return matches


def _workspace_vector_db(embedding_dim, *, storage_file):
    vector_db = (BufferedRelationVectorDB if Path(storage_file).name == "vdb_relationships.json"
                 else StreamingNanoVectorDB)
    return vector_db(embedding_dim, storage_file=storage_file)


@contextmanager
def streaming_vector_storage(*, buffer_relations=False):
    """Use the compatible adapter only inside the native batch writer process."""
    from lightrag.kg import nano_vector_db_impl

    original = nano_vector_db_impl.NanoVectorDB
    nano_vector_db_impl.NanoVectorDB = _workspace_vector_db if buffer_relations else StreamingNanoVectorDB
    try:
        yield
    finally:
        nano_vector_db_impl.NanoVectorDB = original
