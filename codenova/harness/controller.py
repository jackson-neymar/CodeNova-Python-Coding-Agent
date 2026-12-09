"""Durable lifecycle and bounded P2 Propose/Probe/Compose/Adopt orchestration.

An in-flight run after a crash is uncertain. Recovery never restores its Agent
checkpoint or replays shell effects: artifacts remain available for inspection,
and a caller may explicitly start a new run from the original snapshot.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import aclosing, contextmanager
from pathlib import Path

from .compiler import HarnessCompiler, HarnessRuntime
from .evidence import write_json
from .factory import ProbeAgentFactory
from .models import HarnessSpec, TaskEnvelope, VerificationContract, content_hash
from .workspace import ProbeWorkspace, SnapshotError


STAGES = ("CREATED", "SNAPSHOTTED", "BASELINED", "PROPOSED", "PROBED", "COMPOSED",
          "FINAL_EXECUTED", "ADOPTED", "DELIVERED", "REFLECTED")
TERMINAL = {"CANCELLED", "BUDGET_EXHAUSTED", "INVALIDATED", "FAILED"}


class BudgetClient:
    """Count all model calls, including compaction and cache usage, before retry."""
    def __init__(self, client, available: int):
        self.client, self.available, self.used = client, available, 0
        self.in_flight = False

    def __getattr__(self, name):
        return getattr(self.client, name)

    async def stream(self, *args, **kwargs):
        from codenova.tools.base import StreamEnd
        if self.used >= self.available:
            raise RuntimeError("Harness token budget exhausted")
        self.in_flight = True
        async for event in self.client.stream(*args, **kwargs):
            if isinstance(event, StreamEnd):
                self.used += event.input_tokens + event.output_tokens + event.cache_read + event.cache_creation
                self.in_flight = False
            yield event


class HarnessController:
    def __init__(self, directory: Path):
        self.directory = Path(directory).resolve()
        self.workspace = ProbeWorkspace(self.directory / "snapshot")
        self.manifest_path = self.directory / "manifest.json"
        self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8")) if self.manifest_path.exists() else None
        self._running = False

    @contextmanager
    def _exclusive(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "controller.lock").open("a+b") as stream:
            stream.write(b"\0")
            stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                lock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                unlock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                lock = lambda: fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                unlock = lambda: fcntl.flock(stream, fcntl.LOCK_UN)
            try:
                lock()
            except OSError as exc:
                raise RuntimeError("Controller is active in another execution") from exc
            try:
                yield
            finally:
                unlock()

    def initialize(self, task: TaskEnvelope, contract: VerificationContract, *, wall_seconds: float = 900,
                   total_tokens: int = 120000) -> None:
        if self.manifest is not None:
            raise ValueError("Task already initialized")
        snapshot = self.workspace.load()
        if task.snapshot_hash != snapshot.content_hash or task.verification_contract_hash != contract.content_hash:
            raise ValueError("Task snapshot or verification contract mismatch")
        if wall_seconds <= 0 or total_tokens <= 0:
            raise ValueError("Budgets must be positive")
        self.manifest = {"schema_version": 1, "task": task.model_dump(mode="json"),
                         "state": "CREATED", "reason": "", "runs": {}, "history": [],
                         "budget": {"wall_seconds": wall_seconds, "total_tokens": total_tokens,
                                    "elapsed_seconds": 0.0, "used_tokens": 0},
                         "contract": contract.model_dump(mode="json")}
        self.transition("SNAPSHOTTED")

    def _save(self):
        write_json(self.manifest_path, self.manifest)

    def transition(self, state: str, reason: str = "") -> None:
        old = self.manifest["state"]
        if old in TERMINAL or old == "REFLECTED":
            raise ValueError(f"Terminal task: {old}")
        if state not in TERMINAL and (state not in STAGES or STAGES.index(state) != STAGES.index(old) + 1):
            raise ValueError(f"Invalid transition {old} -> {state}")
        self.manifest["state"], self.manifest["reason"] = state, reason
        self.manifest["history"].append({"from": old, "to": state, "reason": reason})
        self._save()

    def recover(self, *, model_config_hash: str, environment_hash: str, permission_policy_hash: str,
                component_hash: str) -> dict:
        with self._exclusive():
            self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return self._recover(model_config_hash=model_config_hash, environment_hash=environment_hash,
                                 permission_policy_hash=permission_policy_hash, component_hash=component_hash)

    def _recover(self, *, model_config_hash: str, environment_hash: str, permission_policy_hash: str,
                 component_hash: str) -> dict:
        task = self.manifest["task"]
        snapshot = self.workspace.load()
        if (snapshot.content_hash != task["snapshot_hash"]
                or content_hash(self.manifest["contract"]) != task["verification_contract_hash"]
                or any(task[k] != value for k, value in {
                    "model_config_hash": model_config_hash, "environment_hash": environment_hash,
                    "permission_policy_hash": permission_policy_hash}.items())
                or any(r["component_hash"] != component_hash for r in self.manifest["runs"].values())):
            raise SnapshotError("Recovery fingerprint mismatch; invalidate and capture a new task")
        for run in self.manifest["runs"].values():
            if run["status"] == "running":
                run["status"] = "uncertain"
                run["reason"] = "Interrupted execution; inspect artifacts or start a new run id. No automatic replay."
        for run_id, run in self.manifest["runs"].items():
            spec = HarnessSpec.model_validate_json((self.directory / "runs" / run_id / "harness.json").read_bytes())
            if HarnessCompiler().compile(spec).content_hash != run["harness_hash"]:
                raise SnapshotError("Recovery harness fingerprint mismatch")
        self._save()
        return self.manifest

    async def execute(self, run_id: str, runtime: HarnessRuntime, factory: ProbeAgentFactory, *,
                      component_hash: str) -> str:
        with self._exclusive():
            self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return await self._execute(run_id, runtime, factory, component_hash=component_hash)

    async def _execute(self, run_id: str, runtime: HarnessRuntime, factory: ProbeAgentFactory, *,
                       component_hash: str, token_limit: int | None = None,
                       wall_limit: float | None = None) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
            raise ValueError("Invalid run id")
        if self._running:
            raise RuntimeError("P1 probes execute sequentially")
        if self.manifest["state"] in TERMINAL or self.manifest["state"] in {"ADOPTED", "DELIVERED", "REFLECTED"}:
            raise ValueError("Task is terminal")
        if run_id in self.manifest["runs"]:
            raise ValueError("Existing runs cannot be replayed; use a new run id")
        if any(run["status"] in {"running", "uncertain"} for run in self.manifest["runs"].values()):
            raise ValueError("Uncertain effects and usage require inspection before starting another execution")
        if any(run["component_hash"] != component_hash for run in self.manifest["runs"].values()):
            raise ValueError("Component fingerprint changed during task")
        frozen_context = self.manifest.get("factory_context_hash")
        if frozen_context is not None and frozen_context != factory.context_hash:
            raise ValueError("Conversation, memory, execution settings or permissions changed during task")
        self.manifest["factory_context_hash"] = factory.context_hash
        budget = self.manifest["budget"]
        remaining = budget["wall_seconds"] - budget["elapsed_seconds"]
        if wall_limit is not None:
            remaining = min(remaining, wall_limit)
        if remaining <= 0 or budget["used_tokens"] >= budget["total_tokens"]:
            self.transition("BUDGET_EXHAUSTED", "No budget for another execution")
            raise RuntimeError("Task budget exhausted")
        self._running = True
        started = time.monotonic()
        execution = None
        metered = None
        record = {"status": "running", "harness_hash": runtime.content_hash, "component_hash": component_hash,
                  "run_id": run_id, **{key: self.manifest["task"][key] for key in (
                      "task_id", "snapshot_hash", "model_config_hash", "environment_hash", "verification_contract_hash")}}
        self.manifest["runs"][run_id] = record
        write_json(self.directory / "runs" / run_id / "harness.json", runtime.spec)
        self._save()  # Persist intent before creating workspace or invoking the model.
        try:
            root = self.workspace.create(run_id)
            record["workspace"] = str(root)
            task = self.manifest["task"]
            execution = factory.create(root, runtime, {
                "task_id": task["task_id"], "run_id": run_id, "harness_hash": runtime.content_hash,
                "snapshot_hash": task["snapshot_hash"], "verification_contract_hash": task["verification_contract_hash"],
            })
            available_tokens = budget["total_tokens"] - budget["used_tokens"]
            metered = BudgetClient(execution.agent.client, min(available_tokens, token_limit) if token_limit else available_tokens)
            execution.agent.client = metered
            record["journal_location"] = str(execution.agent.runtime_journal.path)
            self._save()
            async with asyncio.timeout(max(0, remaining - (time.monotonic() - started))):
                # Event boundaries allow enforcing the shared token ledger before another model turn.
                from codenova.agent import ErrorEvent, PermissionRequest, PermissionResponse, TurnComplete, ToolUseEvent, StreamText
                metrics = {"repeated_searches": 0, "searches_before_read": 0, "tool_calls": 0}
                record["metrics"] = metrics
                seen, read = set(), False
                record["text"] = ""
                async with aclosing(execution.agent.run(execution.conversation)) as events:
                    async for event in events:
                        if isinstance(event, StreamText):
                            record["text"] += event.text
                        if isinstance(event, ToolUseEvent):
                            metrics["tool_calls"] += 1
                            if event.tool_name in {"ReadFile", "RepoRead"}:
                                read = True
                            if event.tool_name in {"Grep", "Glob", "RepoSearch", "RepoLocate"}:
                                key = content_hash({"name": event.tool_name, "args": event.arguments})
                                metrics["repeated_searches"] += int(key in seen)
                                metrics["searches_before_read"] += int(not read)
                                seen.add(key)
                        if isinstance(event, PermissionRequest):
                            event.future.set_result(PermissionResponse.DENY)
                        if isinstance(event, TurnComplete):
                            used = metered.used
                            if used >= metered.available:
                                record["status"] = "budget_exhausted"
                                if budget["used_tokens"] + used >= budget["total_tokens"]:
                                    self.transition("BUDGET_EXHAUSTED", "Token ceiling reached; in-flight response usage may exceed ceiling")
                                break
                        if isinstance(event, ErrorEvent):
                            record["status"] = "error"
                    else:
                        record["status"] = "error" if record["status"] == "error" else "completed"
            if self.manifest["state"] == "SNAPSHOTTED":
                self.transition("BASELINED")
            if budget["used_tokens"] + metered.used >= budget["total_tokens"] and self.manifest["state"] not in TERMINAL:
                record["status"] = "budget_exhausted"
                self.transition("BUDGET_EXHAUSTED", "Token ceiling reached")
            return record["status"]
        except TimeoutError:
            record["status"] = "budget_exhausted"
            if wall_limit is None:
                self.transition("BUDGET_EXHAUSTED", "Wall time ceiling reached")
            return record["status"]
        except asyncio.CancelledError:
            record["status"] = "uncertain"
            self.transition("CANCELLED", "Execution cancelled; do not replay side effects")
            raise
        except Exception:
            record["status"] = "error"
            self.transition("FAILED", "Execution failed; artifacts retained")
            raise
        finally:
            if execution and execution.agent._active_executor:
                await execution.agent._active_executor.cancel()
            budget["elapsed_seconds"] += time.monotonic() - started
            if metered:
                budget["used_tokens"] += metered.used
                record["used_tokens"] = metered.used
                record["usage_complete"] = not metered.in_flight
            record["acceptance"] = "not_run"  # Independent evaluation happens after execution.
            self._save()
            self._running = False

    async def improve(self, factory: ProbeAgentFactory, *, component_hash: str,
                      final_reserve_fraction: float = 0.25, deliver_result: bool = True) -> dict:
        """One sequential round. Interrupted rounds require inspection, never blind replay."""
        if not 0 < final_reserve_fraction < 1:
            raise ValueError("Final reserve fraction must be between zero and one")
        with self._exclusive():
            self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if self.manifest["state"] != "SNAPSHOTTED" or self.manifest["runs"]:
                raise ValueError("P2 requires an unused task snapshot; inspect interrupted artifacts")
            contract = VerificationContract.model_validate(self.manifest["contract"], strict=False)
            if contract.content_hash != self.manifest["task"]["verification_contract_hash"]:
                raise ValueError("Verification protocol changed")
            if not contract.checks:
                raise ValueError("Explicit improvement requires fixed independent checks")
            from .delivery import freeze_changes, deliver
            from .verification import verify
            from .search import propose, candidate, contrast, compose, strategy_key, adopt

            budget = self.manifest["budget"]
            reserve_tokens = max(1, int(budget["total_tokens"] * final_reserve_fraction))
            reserve_wall = budget["wall_seconds"] * final_reserve_fraction
            compiler, base = HarnessCompiler(), HarnessSpec()
            specs, patches, reports = {"baseline": base}, [], []

            async def evaluate(name, spec, tokens, wall):
                try:
                    await self._execute(name, compiler.compile(spec), factory, component_hash=component_hash,
                                        token_limit=max(1, tokens), wall_limit=max(0.01, wall))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.manifest["failure"] = str(exc)
                record = self.manifest["runs"].get(name)
                if not record or "workspace" not in record:
                    return
                started = time.monotonic()
                directory = self.directory / "runs" / name
                try:
                    changes = freeze_changes(self.workspace, Path(record["workspace"]), directory)
                    record["patch_hash"] = content_hash(changes)
                    record["patch"] = changes
                    remaining = budget["wall_seconds"] - budget["elapsed_seconds"]
                    record["verification"] = await verify(self.workspace, name, contract, changes, directory, min(remaining, reserve_wall))
                except asyncio.CancelledError:
                    record["verification_status"] = "uncertain"
                    if self.manifest["state"] not in TERMINAL:
                        self.transition("CANCELLED", "Verification interrupted; artifacts retained for inspection")
                    self._save()
                    raise
                except Exception as exc:
                    record["verification"] = {"outcome": "infrastructure_error", "reason": str(exc)}
                    record["status"] = "error"
                finally:
                    record["acceptance"] = record.get("verification", {}).get("outcome", "not_run")
                    record.setdefault("metrics", {"repeated_searches": 0, "searches_before_read": 0, "tool_calls": 0})
                    budget["elapsed_seconds"] += time.monotonic() - started
                    write_json(directory / "evidence.json", record)
                    self._save()

            # Allocate a finite baseline slice and keep a final execution/verification reserve.
            slice_tokens = max(1, (budget["total_tokens"] - reserve_tokens) // 3)
            slice_wall = max(0.01, (budget["wall_seconds"] - reserve_wall) / 4)
            await evaluate("baseline", base, slice_tokens, slice_wall)
            if self.manifest["state"] not in TERMINAL:
                if self.manifest["state"] == "SNAPSHOTTED":
                    self.transition("BASELINED", "Baseline execution stopped at its reserved slice")
                baseline = self.manifest["runs"]["baseline"]
                patches = propose(self.manifest["task"], baseline)
                write_json(self.directory / "proposals.json", [p.model_dump(mode="json") for p in patches])
                self.transition("PROPOSED")
                executed_patches = []
                for patch in patches:
                    tokens = budget["total_tokens"] - budget["used_tokens"] - reserve_tokens
                    wall = budget["wall_seconds"] - budget["elapsed_seconds"] - reserve_wall
                    if tokens < slice_tokens or wall < slice_wall:
                        self.manifest.setdefault("skipped", []).append({"scope": patch.scope, "reason": "Final reserve preserved"})
                        continue
                    spec = candidate(base, patch)
                    specs[patch.scope] = spec
                    await evaluate(patch.scope, spec, slice_tokens, slice_wall)
                    record = self.manifest["runs"][patch.scope]
                    if "metrics" in record:
                        reports.append(contrast(baseline, record, patch))
                        executed_patches.append(patch)
                    if self.manifest["state"] in TERMINAL:
                        break
                write_json(self.directory / "contrast.json", reports)
                if self.manifest["state"] not in TERMINAL:
                    self.transition("PROBED")
                    combined, decisions = compose(base, executed_patches, reports)
                    write_json(self.directory / "composition.json", {"spec": combined.model_dump(mode="json"), "decisions": decisions})
                    self.transition("COMPOSED")
                    reused = next((name for name, spec in specs.items() if strategy_key(spec) == strategy_key(combined)), None)
                    if reused is None:
                        tokens = budget["total_tokens"] - budget["used_tokens"]
                        wall = budget["wall_seconds"] - budget["elapsed_seconds"]
                        if tokens > 0 and wall > 1:
                            await evaluate("composed", combined, tokens, max(0.01, wall - min(reserve_wall, wall / 2)))
                        else:
                            self.manifest.setdefault("skipped", []).append({"scope": "composed", "reason": "Budget insufficient; unexecuted configuration excluded"})
                    else:
                        self.manifest["composition_reused_run"] = reused
                    if self.manifest["state"] not in TERMINAL:
                        self.transition("FINAL_EXECUTED")

            adoption = adopt(self.manifest["runs"])
            write_json(self.directory / "adoption.json", adoption)
            self.manifest["adoption"] = adoption
            if self.manifest["state"] not in TERMINAL:
                self.transition("ADOPTED")
            selected = self.manifest["runs"].get(adoption["run_id"], {})
            delivery = {"status": "retained", "reason": "Unverified or preview-only result; artifacts retained"}
            if deliver_result and adoption["success"]:
                directory = self.directory / "runs" / adoption["run_id"]
                if content_hash(selected["patch"]) != selected["patch_hash"]:
                    raise SnapshotError("Selected patch changed after verification")
                delivery = deliver(self.workspace, selected["patch"], directory)
            write_json(self.directory / "delivery.json", delivery)
            self.manifest["delivery"] = delivery
            if delivery["status"] == "delivered" and self.manifest["state"] not in TERMINAL:
                self.transition("DELIVERED")
            self._save()
            return {"adoption": adoption, "delivery": delivery, "budget": budget,
                    "text": selected.get("text", ""), "directory": str(self.directory)}
