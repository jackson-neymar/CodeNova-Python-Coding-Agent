"""Replayable content snapshots and private Git copies, without user Git mutations.

Copies deliberately bypass Worktree setup: no dependency links, hooks, or shared
Git administration. This is filesystem isolation, not an OS/process sandbox.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath

from .evidence import write_json
from .models import ContractModel, content_hash


class SnapshotError(RuntimeError):
    pass


class SnapshotFile(ContractModel):
    path: str
    sha256: str
    executable: bool = False


class WorkspaceSnapshot(ContractModel):
    source: str
    base_commit: str | None
    files: tuple[SnapshotFile, ...]
    index_patch_hash: str
    bundle_hash: str | None = None
    limitations: tuple[str, ...] = (
        "Ignored dependencies and external services are not captured; no OS sandbox is implied.",
    )

    @property
    def content_hash(self) -> str:
        return content_hash(self)


def git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    # Ignore inherited Git directory/index overrides; never run repository hooks.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.autocrlf=false",
         "-C", str(root), *args], input=data, capture_output=True, timeout=60, env=env,
    )
    if result.returncode:
        raise SnapshotError(result.stderr.decode(errors="replace").strip())
    return result.stdout


def safe_path(root: Path, name: str) -> Path:
    rel = PurePosixPath(name)
    if (not name or rel.is_absolute() or ".." in rel.parts or "\\" in name
            or ":" in name or rel.parts[0].lower() == ".git"):
        raise SnapshotError(f"Unsafe snapshot path: {name!r}")
    path = root.joinpath(*rel.parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise SnapshotError(f"Path escapes snapshot: {name!r}")
    return path


def _excluded(name: str) -> bool:
    return name.startswith(tuple(f".codenova/{part}/" for part in (
        "harness", "runtime", "sessions", "worktrees", "traces", "probe",
    )))


class ProbeWorkspace:
    def __init__(self, directory: Path):
        self.directory = Path(directory).resolve()

    def _inventory(self, root: Path) -> tuple[str | None, bytes, list[tuple[str, bytes, bool]]]:
        if (root / ".git").exists():
            if Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel")).strip()).resolve() != root:
                raise SnapshotError("Snapshot requires the repository root")
            commit = git(root, "rev-parse", "HEAD").decode().strip()
            entries = git(root, "ls-files", "--stage", "-z").split(b"\0")
            if any(e and (e.startswith(b"160000 ") or e.split(b"\t", 1)[0][-1:] != b"0") for e in entries):
                raise SnapshotError("Submodules or unmerged index cannot be replayed")
            flags = git(root, "ls-files", "-v", "-z").split(b"\0")
            if any(e and (e[:1] == b"S" or e[:1].islower()) for e in flags):
                raise SnapshotError("Sparse or assume-unchanged index flags cannot be replayed")
            if (git(root, "diff", "--cached", "--raw", "--ita-visible-in-index", "HEAD")
                    != git(root, "diff", "--cached", "--raw", "--ita-invisible-in-index", "HEAD")):
                raise SnapshotError("Intent-to-add index cannot be replayed")
            names = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split(b"\0")
            patch = git(root, "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", "HEAD")
        else:
            # Conservative non-Git fallback; ignored dependency trees are never copied.
            commit, patch = None, b""
            names = []
            for directory, dirs, files in os.walk(root, followlinks=False):
                dirs[:] = [d for d in dirs if d not in {".git", ".venv", "node_modules", "vendor", "__pycache__", ".pytest_cache"}]
                if any((Path(directory) / d).is_symlink() or getattr(Path(directory) / d, "is_junction", lambda: False)() for d in dirs):
                    raise SnapshotError("Directory symlinks are not replayable")
                names.extend(os.fsencode((Path(directory) / f).relative_to(root).as_posix()) for f in files)
        files, total = [], 0
        for name in sorted(set(os.fsdecode(n) for n in names if n)):
            if _excluded(name):
                continue
            path = safe_path(root, name)
            if path.is_symlink() or any(p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in (path, *path.parents) if p != root):
                raise SnapshotError(f"Symlink cannot be safely replayed: {name}")
            if not path.exists():  # tracked deletion
                continue
            if not path.is_file():
                raise SnapshotError(f"Not a regular file: {name}")
            if path.stat().st_size > 32 * 1024 * 1024:
                raise SnapshotError(f"Declare large resources separately: {name}")
            data = path.read_bytes()
            total += len(data)
            if total > 256 * 1024 * 1024:
                raise SnapshotError("Snapshot exceeds 256 MiB")
            files.append((name, data, bool(path.stat().st_mode & stat.S_IXUSR)))
        return commit, patch, files

    def capture(self, source: Path) -> WorkspaceSnapshot:
        source = Path(source).resolve()
        if (self.directory / "snapshot.json").exists():
            raise SnapshotError("Snapshot already exists")
        self.directory.mkdir(parents=True, exist_ok=False)
        commit, patch, files = self._inventory(source)
        blobs = self.directory / "blobs"
        blobs.mkdir(exist_ok=True)
        entries = []
        for name, data, executable in files:
            digest = hashlib.sha256(data).hexdigest()
            (blobs / digest).write_bytes(data)
            entries.append(SnapshotFile(path=name, sha256=digest, executable=executable))
        (self.directory / "index.patch").write_bytes(patch)
        if commit:
            # Self-contained objects survive source branch movement and garbage collection.
            git(source, "bundle", "create", str(self.directory / "base.bundle"), "HEAD")
        snapshot = WorkspaceSnapshot(source=str(source), base_commit=commit, files=tuple(entries),
                                     index_patch_hash=hashlib.sha256(patch).hexdigest(),
                                     bundle_hash=hashlib.sha256((self.directory / "base.bundle").read_bytes()).hexdigest() if commit else None)
        if (commit, patch, files) != self._inventory(source):
            raise SnapshotError("Workspace changed during capture; retry with a new snapshot directory")
        write_json(self.directory / "snapshot.json", snapshot)
        return snapshot

    def load(self) -> WorkspaceSnapshot:
        snapshot = WorkspaceSnapshot.model_validate_json((self.directory / "snapshot.json").read_bytes())
        patch = (self.directory / "index.patch").read_bytes()
        if hashlib.sha256(patch).hexdigest() != snapshot.index_patch_hash:
            raise SnapshotError("Index artifact hash mismatch")
        if snapshot.base_commit and hashlib.sha256((self.directory / "base.bundle").read_bytes()).hexdigest() != snapshot.bundle_hash:
            raise SnapshotError("Git bundle artifact hash mismatch")
        for entry in snapshot.files:
            safe_path(self.directory / "validation", entry.path)
            if not re.fullmatch(r"[0-9a-f]{64}", entry.sha256):
                raise SnapshotError("Invalid blob hash")
            if hashlib.sha256((self.directory / "blobs" / entry.sha256).read_bytes()).hexdigest() != entry.sha256:
                raise SnapshotError(f"Content artifact hash mismatch: {entry.path}")
        return snapshot

    def create(self, run_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
            raise SnapshotError("Invalid run id")
        snapshot = self.load()
        root = self.directory / "workspaces" / run_id
        root.mkdir(parents=True, exist_ok=False)  # Never silently reuse a partial execution.
        if snapshot.base_commit:
            git(root, "init")
            git(root, "fetch", str(self.directory / "base.bundle"), "HEAD")
            git(root, "update-ref", "HEAD", snapshot.base_commit)
            git(root, "read-tree", snapshot.base_commit)
            patch = (self.directory / "index.patch").read_bytes()
            if patch:
                git(root, "apply", "--cached", "--binary", "-", data=patch)
            git(root, "config", "core.hooksPath", str(root / ".codenova" / "disabled-hooks"))
        for entry in snapshot.files:
            path = safe_path(root, entry.path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((self.directory / "blobs" / entry.sha256).read_bytes())
            if os.name != "nt":
                path.chmod(0o755 if entry.executable else 0o644)
        return root

    def source_unchanged(self) -> bool:
        snapshot = self.load()
        commit, patch, files = self._inventory(Path(snapshot.source))
        entries = tuple(SnapshotFile(path=n, sha256=hashlib.sha256(d).hexdigest(), executable=x) for n, d, x in files)
        return (commit == snapshot.base_commit and entries == snapshot.files
                and hashlib.sha256(patch).hexdigest() == snapshot.index_patch_hash)
