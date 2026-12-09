"""P2 risk tests use real snapshot/verification/delivery and deterministic executors."""
import sys
from types import SimpleNamespace

import pytest

from codenova.agent import ToolUseEvent, TurnComplete
from codenova.harness.controller import HarnessController
from codenova.harness.models import TaskEnvelope, VerificationCheck, VerificationContract
from codenova.tools.base import StreamEnd


class Client:
    async def stream(self, *args, **kwargs):
        yield StreamEnd("end_turn", input_tokens=10, output_tokens=5)


class Factory:
    context_hash = "frozen-context"

    def __init__(self, source, *, tamper=False, conflict=False, composition_fails=False):
        self.source = source
        self.tamper, self.conflict, self.composition_fails = tamper, conflict, composition_fails
        self.created = []

    def create(self, root, runtime, context):
        name = context["run_id"]
        self.created.append(name)
        factory = self

        class Agent:
            client = Client()
            runtime_journal = SimpleNamespace(path=root / "journal.jsonl")
            _active_executor = None

            async def run(self, conversation):
                # Baseline has two repeated searches before reading. General
                # removes a repeat; domain reads first; composed does both.
                if name in {"domain", "composed"}:
                    yield ToolUseEvent("ReadFile", "read", {"file_path": "value.py"})
                for i in range(3 if name in {"baseline", "domain"} else 2):
                    yield ToolUseEvent("RepoSearch", str(i), {"query": "value"})
                yield ToolUseEvent("ReadFile", "read", {"file_path": "value.py"})
                value = "bad" if name == "baseline" or (name == "composed" and factory.composition_fails) else "good"
                (root / "value.py").write_text(value)
                if factory.tamper:
                    (root / "test_fixed.py").write_text("raise SystemExit(0)")
                    (root / "value.py").write_text("bad")
                if factory.conflict and name == "domain":
                    (factory.source / "value.py").write_text("user update")
                async for _ in self.client.stream():
                    pass
                yield TurnComplete(1)

        return SimpleNamespace(agent=Agent(), conversation=None)


def setup(tmp_path, *, total_tokens=1000):
    source = tmp_path / "repo"
    source.mkdir()
    (source / "value.py").write_text("bad")
    (source / "test_fixed.py").write_text(
        "from pathlib import Path\nassert Path('value.py').read_text() == 'good'\n")
    control = HarnessController(tmp_path / "control")
    snapshot = control.workspace.capture(source)
    contract = VerificationContract(checks=(VerificationCheck(id="fixed", cwd=".",
        command=f'"{sys.executable}" test_fixed.py', source="user regression"),), limitations=())
    task = TaskEnvelope(task_id="task", goal="Fix Python value.py", started_at="2026-12-09T00:00:00Z",
        repo_identity=str(source), base_commit=None, snapshot_hash=snapshot.content_hash,
        instructions_hash="fixed", conversation_hash="frozen", model_config_hash="model", environment_hash="env",
        permission_policy_hash="permission", verification_contract_hash=contract.content_hash)
    control.initialize(task, contract, total_tokens=total_tokens)
    return source, control


@pytest.mark.asyncio
async def test_new_composition_reexecutes_and_failure_falls_back_to_verified_probe(tmp_path):
    source, control = setup(tmp_path)
    factory = Factory(source, composition_fails=True)
    result = await control.improve(factory, component_hash="components")
    assert factory.created == ["baseline", "general", "domain", "composed"]
    assert control.manifest["runs"]["composed"]["acceptance"] == "fail"
    assert result["adoption"]["run_id"] == "general"
    assert result["adoption"]["success"] and not result["adoption"]["promote"]
    assert (source / "value.py").read_text() == "good"
    assert control.manifest["state"] == "DELIVERED"
    assert (control.directory / "contrast.json").exists()


@pytest.mark.asyncio
async def test_original_tests_are_used_when_candidate_weakens_assertions(tmp_path):
    source, control = setup(tmp_path)
    result = await control.improve(Factory(source, tamper=True), component_hash="components")
    assert not result["adoption"]["success"]
    assert all(run["acceptance"] == "fail" for run in control.manifest["runs"].values())
    assert result["delivery"]["status"] == "retained"
    assert "assert" in (source / "test_fixed.py").read_text()
    assert (source / "value.py").read_text() == "bad"


@pytest.mark.asyncio
async def test_user_edits_block_delivery_and_reentry_never_replays(tmp_path):
    source, control = setup(tmp_path)
    factory = Factory(source, conflict=True)
    result = await control.improve(factory, component_hash="components")
    assert result["delivery"]["status"] == "conflict"
    assert (source / "value.py").read_text() == "user update"
    assert (control.directory / "runs" / result["adoption"]["run_id"] / "patch.json").exists()
    with pytest.raises(ValueError, match="unused task snapshot"):
        await control.improve(factory, component_hash="components")


@pytest.mark.asyncio
async def test_low_budget_never_claims_success_or_overwrites_source(tmp_path):
    source, control = setup(tmp_path, total_tokens=1)
    result = await control.improve(Factory(source), component_hash="components")
    assert not result["adoption"]["success"]
    assert result["budget"]["used_tokens"] == 15
    assert (source / "value.py").read_text() == "bad"


@pytest.mark.asyncio
async def test_fixed_protocol_tampering_prevents_any_model_execution(tmp_path):
    source, control = setup(tmp_path)
    control.manifest["contract"]["checks"][0]["command"] = "echo bypass"
    control._save()
    factory = Factory(source)
    with pytest.raises(ValueError, match="protocol changed"):
        await control.improve(factory, component_hash="components")
    assert not factory.created


@pytest.mark.asyncio
async def test_verifier_failure_excludes_only_that_run_and_preserves_verified_result(tmp_path, monkeypatch):
    from codenova.harness import verification
    original = verification.verify
    async def verify(workspace, run_id, *args, **kwargs):
        if run_id == "general":
            raise OSError("verification environment unavailable")
        return await original(workspace, run_id, *args, **kwargs)
    monkeypatch.setattr(verification, "verify", verify)
    source, control = setup(tmp_path)
    result = await control.improve(Factory(source), component_hash="components")
    assert control.manifest["runs"]["general"]["acceptance"] == "infrastructure_error"
    assert result["adoption"]["run_id"] == "domain"
    assert result["adoption"]["success"]
    assert control.manifest["composition_reused_run"] == "domain"


@pytest.mark.asyncio
async def test_final_reserve_skips_unaffordable_probe_without_reusing_its_evidence(tmp_path):
    source, control = setup(tmp_path, total_tokens=35)
    factory = Factory(source)
    result = await control.improve(factory, component_hash="components")
    assert "domain" not in factory.created
    assert any(item["scope"] == "domain" for item in control.manifest["skipped"])
    assert not result["adoption"]["success"]


@pytest.mark.asyncio
async def test_explicit_cli_runs_real_agents_and_preserves_ndjson_contract(tmp_path, monkeypatch, capsys):
    import json
    from codenova.__main__ import _run_prompt
    from codenova.config import AppConfig, ProviderConfig
    from codenova.harness.models import HarnessConfig
    from codenova.permissions import PermissionMode
    from codenova import client

    source = tmp_path / "source"
    source.mkdir()
    (source / "accept.py").write_text("assert True\n")
    monkeypatch.chdir(source)
    monkeypatch.setattr(client, "create_client", lambda provider: Client())
    async def resolve(provider):
        pass
    monkeypatch.setattr(client, "resolve_context_window", resolve)
    config = AppConfig([ProviderConfig("test", "anthropic", "http://localhost", "test")],
                       harness=HarnessConfig(enabled=True, trigger="explicit", total_tokens=1000))
    await _run_prompt(config, PermissionMode.DEFAULT, None, "Inspect Python project", "stream-json",
                      harness_checks=(f'"{sys.executable}" accept.py',), harness_protected_paths=("accept.py",))
    output = capsys.readouterr()
    event = json.loads(output.out.strip())
    assert event["type"] == "result"
    assert event["harness"]["adoption"]["run_id"] == "baseline"
    assert event["harness"]["adoption"]["success"]
    manifest_path = next(source.glob(".codenova/harness/runs/*/manifest.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["composition_reused_run"] == "baseline"
    assert manifest["contract"]["protected_paths"] == ["accept.py"]
