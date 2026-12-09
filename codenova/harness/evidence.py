"""Local observation artifacts, without retries, extra model calls or workspace writes."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import time
import uuid
from importlib import metadata as package_metadata
from datetime import datetime, timezone
from pathlib import Path

from .compiler import HarnessCompiler
from .models import CheckEvidence, HarnessSpec, RunEvidence, TaskEnvelope, VerificationContract, content_hash
from .verification import command_status


def write_json(path: Path, value: object) -> None:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True, timeout=30).stdout


def capture_inventory(root: Path) -> dict:
    """Fingerprint dirty/tracked/untracked content; P0 does not save replayable copies."""
    files = {}
    limitations = ["Inventory only; no replayable workspace, dependency or external-service snapshot."]
    try:
        commit = _git(root, "rev-parse", "HEAD").decode().strip()
        names = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
        index_hash = hashlib.sha256(_git(root, "diff", "--cached", "--binary")).hexdigest()
        for name in sorted(set(os.fsdecode(item) for item in names.split(b"\0") if item)):
            if name.startswith((".codenova/harness/", ".codenova/runtime/", ".codenova/sessions/")):
                continue
            path = root / name
            # Do not follow symlinks into resources outside the repository.
            if path.is_symlink():
                files[name] = {"symlink": os.readlink(path)}
            elif path.is_file():
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                files[name] = {"sha256": digest, "mode": path.stat().st_mode}
            else:
                files[name] = {"missing": True}
    except (OSError, subprocess.SubprocessError) as exc:
        commit, index_hash = None, None
        limitations.append(f"Repository inventory incomplete: {type(exc).__name__}")
    return {"base_commit": commit, "index_hash": index_hash, "files": files, "limitations": limitations}


class HarnessObservation:
    def __init__(self) -> None:
        self.agent = None
        self.task = None
        self.started = time.monotonic()
        self.task_id = uuid.uuid4().hex
        self.had_error = False

    def start(self, agent, config, provider, prompt: str, instructions: str) -> None:
        self.agent = agent
        root = Path(agent.work_dir).resolve()
        inventory = capture_inventory(root)
        self.directory = root / ".codenova" / "harness" / "runs" / self.task_id
        runtime = HarnessCompiler().compile(HarnessSpec())
        agent.harness_runtime = runtime
        contract = VerificationContract()
        # Explicit allowlist: api_key, headers, env and credentials never enter artifacts.
        model_config = {key: getattr(provider, key) for key in (
            "name", "protocol", "model", "thinking", "context_window", "max_output_tokens"
        )}
        model_config.update(endpoint_hash=content_hash(provider.base_url),
                            resolved_context_window=provider.get_context_window(),
                            resolved_max_output_tokens=provider.get_max_output_tokens())
        environment = {"python": platform.python_version(), "platform": platform.platform(),
                       "packages": {dist.metadata["Name"]: dist.version for dist in package_metadata.distributions()
                                    if dist.metadata["Name"]}}
        policy_files = {}
        for scope in (Path.home(), root):
            for name in ("permissions.yaml", "permissions.local.yaml"):
                path = scope / ".codenova" / name
                if path.is_file():
                    policy_files[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        permission = {"mode": agent.permission_mode.value, "files": policy_files}
        self.task = TaskEnvelope(
            task_id=self.task_id, goal=prompt, started_at=datetime.now(timezone.utc).isoformat(),
            repo_identity=str(root), base_commit=inventory["base_commit"],
            snapshot_hash=content_hash(inventory), instructions_hash=content_hash(instructions),
            conversation_hash=content_hash([{"role": "user", "content": prompt}]),
            model_config_hash=content_hash(model_config), environment_hash=content_hash(environment),
            permission_policy_hash=content_hash(permission), verification_contract_hash=contract.content_hash,
        )
        write_json(self.directory / "snapshot.json", inventory)
        write_json(self.directory / "verification.json", contract)
        write_json(self.directory / "harness.json", runtime.spec)
        write_json(self.directory / "manifest.json", {
            "task": self.task.model_dump(mode="json"), "harness_hash": runtime.content_hash,
            "mode": "observe", "state": "observing", "model": model_config, "environment": environment,
            "component_hashes": {
                "tools": content_hash(agent.registry.get_all_schemas(agent.protocol)),
                "hooks": content_hash(config.raw_hooks), "mcp": content_hash([str(s) for s in config.mcp_servers]),
            },
            "limitations": inventory["limitations"],
        })
        agent.harness_context = {"task_id": self.task_id, "run_id": self.task_id + "-baseline",
                                 "harness_hash": runtime.content_hash, "snapshot_hash": self.task.snapshot_hash,
                                 "verification_contract_hash": contract.content_hash}
        agent._record_runtime_event("harness_observation_started", payload=agent.harness_context)

    def finish(self, execution_status: str) -> None:
        if self.task is None:
            return
        agent = self.agent
        journal = agent.runtime_journal
        events = journal.verify() if journal else []
        checks = []
        for event in events:
            meta = event.payload.get("metadata") or {}
            if meta.get("kind") != "command":
                continue
            artifact = f"commands/{event.sequence}.json"
            output = journal.get_committed_tool_result(event.idempotency_key) or event.payload
            # Full, untruncated output remains a local artifact, separate from the model context.
            write_json(self.directory / artifact, {"output": output.get("output", ""), "metadata": meta})
            checks.append(CheckEvidence(
                check_id=event.tool_call_id, command=meta["command"], cwd=meta["cwd"],
                exit_code=meta.get("exit_code"), elapsed_seconds=meta.get("elapsed_seconds", 0.0),
                status=command_status(meta), output_artifact=artifact,
                output_hash=hashlib.sha256((self.directory / artifact).read_bytes()).hexdigest(),
            ))
        evidence = RunEvidence(
            run_id=self.task_id + "-baseline", task_id=self.task_id,
            harness_hash=agent.harness_runtime.content_hash, snapshot_hash=self.task.snapshot_hash,
            verification_contract_hash=self.task.verification_contract_hash,
            model_config_hash=self.task.model_config_hash, environment_hash=self.task.environment_hash,
            journal_location=str(journal.path) if journal else "", execution_status=execution_status,
            checks=tuple(checks), input_tokens=agent.total_input_tokens, output_tokens=agent.total_output_tokens,
            cache_read_tokens=sum(e.payload.get("cache_read", 0) for e in events if e.event_type == "harness_model_usage"),
            cache_creation_tokens=sum(e.payload.get("cache_creation", 0) for e in events if e.event_type == "harness_model_usage"),
            elapsed_seconds=time.monotonic() - self.started,
            tool_errors=sum(e.event_type == "tool_failed" for e in events),
            compression_events=sum(e.event_type == "context_compacted" for e in events),
            limitations=("Observed commands are not independent acceptance checks; task success is unknown.",
                         "Child-agent usage and external effects are not included in P0 evidence."),
        )
        write_json(self.directory / "evidence.json", evidence)
        manifest_path = self.directory / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["state"] = execution_status
        manifest["evidence_hash"] = content_hash(evidence)
        write_json(manifest_path, manifest)
        agent._record_runtime_event("harness_observation_completed", payload={"evidence_hash": content_hash(evidence)})
