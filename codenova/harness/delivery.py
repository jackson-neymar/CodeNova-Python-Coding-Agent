"""Freeze snapshot-relative changes before verification and guarded delivery."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .evidence import write_json
from .workspace import ProbeWorkspace, SnapshotError, safe_path


def freeze_changes(workspace: ProbeWorkspace, root: Path, directory: Path) -> list[dict]:
    snapshot = workspace.load()
    before = {f.path: (f.sha256, f.executable) for f in snapshot.files}
    _, _, inventory = workspace._inventory(root)
    after = {name: (hashlib.sha256(data).hexdigest(), executable) for name, data, executable in inventory}
    blobs = directory / "patch-blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    changes = [{"path": name, "sha256": after[name][0] if name in after else None,
                "executable": after[name][1] if name in after else False}
               for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)]
    required = {change["sha256"] for change in changes if change["sha256"]}
    for name, data, _ in inventory:
        digest = after[name][0]
        if digest in required:
            (blobs / digest).write_bytes(data)
    write_json(directory / "patch.json", changes)
    return changes


def apply_changes(root: Path, changes: list[dict], blobs: Path) -> None:
    # Validate the complete patch before the first write.
    for change in changes:
        safe_path(root, change["path"])
        if change["sha256"]:
            data = (blobs / change["sha256"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != change["sha256"]:
                raise SnapshotError("Patch artifact hash mismatch")
    for change in changes:
        path = safe_path(root, change["path"])
        if change["sha256"] is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((blobs / change["sha256"]).read_bytes())
            if os.name != "nt":
                path.chmod(0o755 if change["executable"] else 0o644)


def deliver(workspace: ProbeWorkspace, changes: list[dict], directory: Path) -> dict:
    if not workspace.source_unchanged():
        return {"status": "conflict", "reason": "User workspace changed; patch retained for manual merge."}
    apply_changes(Path(workspace.load().source), changes, directory / "patch-blobs")
    return {"status": "delivered", "changed_files": [c["path"] for c in changes]}
