"""Persist a completed workspace text phase outside the active and staging indexes."""

from shutil import copy2

from kg_pilot import native_library as lib


RECEIPT = "workspace-text-checkpoint.json"
DIRECTORY = "workspace-text-checkpoint"
POLICY = "workspace-text-v1"


def read_receipt(root):
    try:
        receipt = lib.read_json(root / RECEIPT)
    except (OSError, ValueError):
        return {}
    return receipt if isinstance(receipt, dict) and receipt.get("policy") == POLICY else {}


def identity(root, manifest, rows):
    documents = {}
    for row in rows:
        key = row["id"]
        preflight = root / "documents" / key / "preflight.json"
        if not preflight.is_file():
            return None
        documents[key] = {"sha256": row["sha256"], "preflight_sha256": lib.file_hash(preflight)}
    return {"policy": POLICY, "generation": manifest["generation"],
            "base_storage_sha256": manifest["storage_sha256"], "documents": documents}


def matches_base(receipt, manifest):
    return (receipt.get("generation") == manifest["generation"]
            and receipt.get("base_storage_sha256") == manifest["storage_sha256"])


def _snapshot_directory(root):
    path = root.resolve() / DIRECTORY
    if path.resolve() != path:
        raise ValueError("Invalid workspace checkpoint location")
    return path


def load(root, expected):
    receipt = read_receipt(root)
    if not expected or any(receipt.get(key) != value for key, value in expected.items()):
        return None
    try:
        path = _snapshot_directory(root)
        if lib.storage_signature(path) == receipt.get("storage_sha256"):
            return path
    except (OSError, ValueError):
        pass
    print(lib.now(), "WORKSPACE TEXT CHECKPOINT INVALID", flush=True)
    return None


def save(root, slot, expected):
    path = _snapshot_directory(root)
    path.mkdir(exist_ok=True)
    names = {file.name for file in slot.iterdir() if file.is_file()}
    for file in path.iterdir():
        if (not file.is_file() or file.resolve() != file
                or file.suffix not in {".json", ".graphml"}):
            raise ValueError("Unexpected file in the workspace text checkpoint")
    # Invalidate the receipt before overwriting the only checkpoint copy. The
    # current writer's files and the published generation are separate.
    (root / RECEIPT).unlink(missing_ok=True)
    for file in path.iterdir():
        if file.name not in names:
            file.unlink()
    for name in sorted(names):
        copy2(slot / name, path / name)
    receipt = {**expected, "storage_sha256": lib.storage_signature(path, sync=True), "at": lib.now()}
    lib.save(root / RECEIPT, receipt)


def resume_rows(root, ready, limit):
    receipt = read_receipt(root)
    documents = receipt.get("documents")
    if not isinstance(documents, dict) or not 0 < len(documents) <= limit:
        return []
    manifest = lib.read_json(root / "manifest.json")
    if not matches_base(receipt, manifest):
        return []
    rows = [row for row in ready if row["id"] in documents]
    expected = identity(root, manifest, rows)
    return rows if expected and expected["documents"] == documents else []
