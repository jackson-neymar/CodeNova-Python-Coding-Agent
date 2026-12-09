"""Risk-focused P0 checks; no API access or paid model calls."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest
from pydantic import ValidationError

from codenova.agent import Agent
from codenova.client import LLMClient
from codenova.config import AppConfig, ProviderConfig, _load_single_file, _merge_config
from codenova.conversation import ConversationManager
from codenova.harness.compiler import HarnessCompiler
from codenova.harness.evidence import HarnessObservation, capture_inventory
from codenova.harness.models import HarnessConfig, HarnessSpec, VerificationCheck, VerificationContract
from codenova.harness.verification import acceptance_status, command_status
from codenova.runtime import ExecutionJournal
from codenova.tools import create_default_registry
from codenova.tools.base import StreamEnd, TextDelta, ToolCallComplete
from codenova.tools.bash import Bash, Params
from codenova.validator import ConfigError, validate_harness


class FakeClient(LLMClient):
    def __init__(self, command=None):
        self.command = command
        self.prompts = []

    async def stream(self, conversation, system="", tools=None):
        self.prompts.append(system)
        if self.command and len(self.prompts) == 1:
            yield ToolCallComplete("command-1", "Bash", {"command": self.command})
        else:
            yield TextDelta("Tests passed")  # Deliberate unsupported model claim.
        yield StreamEnd("end_turn", input_tokens=10, output_tokens=5)


def test_config_overlay_can_explicitly_disable_and_preserve_unspecified_fields(tmp_path):
    prefix = "providers:\n  - {name: test, protocol: openai, base_url: 'http://localhost', model: test}\n"
    base_path = tmp_path / "base.yaml"
    local_path = tmp_path / "local.yaml"
    base_path.write_text(prefix + "harness: {enabled: true, trigger: observe}\n", encoding="utf-8")
    local_path.write_text(prefix + "harness: {enabled: false}\n", encoding="utf-8")
    merged = _merge_config(_load_single_file(base_path), _load_single_file(local_path))
    assert not merged.harness.enabled
    assert merged.harness.trigger == "observe"
    assert validate_harness(None) == HarnessConfig().model_dump()


@pytest.mark.parametrize("raw", [{"enabled": "false"}, {"trigger": []}, {"permissions": "bypass"}, []])
def test_invalid_config_is_rejected(raw):
    with pytest.raises(ConfigError):
        validate_harness(raw)


def test_compiler_rejects_unreviewed_and_permission_mutations():
    with pytest.raises(ValidationError):
        HarnessSpec(permission_mode="bypassPermissions")
    with pytest.raises(ValidationError):
        HarnessSpec(recursive_harness_search=True)
    with pytest.raises(ValueError, match="Unreviewed"):
        HarnessCompiler().compile(HarnessSpec(prompt_fragments=("arbitrary-prompt",)))
    spec = HarnessSpec(repo_search_max_tokens=1200)
    runtime = HarnessCompiler().compile(spec)
    original = {"query": "bug", "max_tokens": 9000}
    assert runtime.tool_arguments("RepoSearch", original)["max_tokens"] == 1200
    assert original["max_tokens"] == 9000
    assert runtime.tool_arguments("RepoSearch", {"query": "bug"})["max_tokens"] == 1200
    with pytest.raises(ValidationError):
        spec.repo_search_max_tokens = 5000


@pytest.mark.asyncio
async def test_bash_records_real_failure_without_changing_legacy_semantics(tmp_path):
    bash = Bash()
    bash.work_dir = str(tmp_path)
    result = await bash.execute(Params(command=f'"{sys.executable}" -c "raise SystemExit(5)"'))
    assert not result.is_error  # Preserve the existing tool protocol.
    assert result.metadata["exit_code"] == 5
    assert result.metadata["cwd"] == str(tmp_path)
    assert command_status(result.metadata) == "fail"
    assert command_status({"status": "timeout"}) == "infrastructure_error"
    assert command_status({}) == "not_run"


def test_missing_checks_never_pass_acceptance():
    assert acceptance_status(VerificationContract(), {}) == "not_run"
    contract = VerificationContract(checks=(VerificationCheck(
        id="fixed-test", command="pytest -q", cwd=".", source="user requirement"
    ),))
    assert acceptance_status(contract, {}) == "not_run"
    assert acceptance_status(contract, {"fixed-test": "fail"}) == "fail"
    assert acceptance_status(contract, {"fixed-test": "pass"}) == "pass"


@pytest.mark.parametrize("completion_api", [False, True])
@pytest.mark.asyncio
async def test_policy_applies_to_both_entrypoints_and_replay_keeps_metadata(tmp_path, completion_api):
    runtime = HarnessCompiler().compile(HarnessSpec(prompt_fragments=("locate-before-edit-v1",)))
    client = FakeClient(f'"{sys.executable}" -c "print(42)"')
    journal = ExecutionJournal(tmp_path / "journal.jsonl")
    agent = Agent(client, create_default_registry(), "anthropic", work_dir=str(tmp_path),
                  runtime_journal=journal, harness_runtime=runtime)
    conv = ConversationManager()
    if completion_api:
        await agent.run_to_completion("inspect", conv)
    else:
        conv.add_user_message("inspect")
        async for _ in agent.run(conv):
            pass
    assert all(runtime.prompt_policy in prompt for prompt in client.prompts)
    recovered = ExecutionJournal(journal.path)
    assert recovered.get_committed_tool_result("command-1")["metadata"]["exit_code"] == 0
    agent.runtime_journal = recovered
    result = await agent._execute_single_tool_direct(ToolCallComplete("command-1", "Bash", {}))
    assert result.result.metadata["exit_code"] == 0  # Empty arguments could not execute again.


@pytest.mark.asyncio
async def test_observation_preserves_failure_evidence_and_distrusts_model_claim(tmp_path):
    provider = ProviderConfig("test", "anthropic", "http://localhost", "test", api_key="do-not-persist")
    client = FakeClient(f'"{sys.executable}" -c "raise SystemExit(1)"')
    agent = Agent(client, create_default_registry(), "anthropic", work_dir=str(tmp_path),
                  runtime_journal=ExecutionJournal(tmp_path / "journal.jsonl"))
    observation = HarnessObservation()
    observation.start(agent, AppConfig([provider]), provider, "fix bug", "constraints")
    conv = ConversationManager()
    conv.add_user_message("fix bug")
    async for _ in agent.run(conv):
        pass
    observation.finish("completed")
    evidence = json.loads((observation.directory / "evidence.json").read_text(encoding="utf-8"))
    assert evidence["execution_status"] == "completed"
    assert evidence["outcome"] == "not_run"
    assert evidence["checks"][0]["status"] == "fail"
    assert evidence["checks"][0]["exit_code"] == 1
    for path in observation.directory.glob("*.json"):
        assert "do-not-persist" not in path.read_text(encoding="utf-8")
    tool_events = [e for e in agent.runtime_journal.verify() if e.event_type == "tool_succeeded"]
    assert tool_events[0].payload["task_id"] == observation.task_id


def test_inventory_detects_dirty_untracked_and_index_changes(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], capture_output=True, check=True)
    git("init")
    (tmp_path / "a.py").write_text("x = 1\n")
    git("add", "a.py")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "initial")
    initial = capture_inventory(tmp_path)
    (tmp_path / "a.py").write_text("x = 2\n")
    dirty = capture_inventory(tmp_path)
    assert dirty["files"] != initial["files"]
    git("add", "a.py")
    assert capture_inventory(tmp_path)["index_hash"] != dirty["index_hash"]
    (tmp_path / "untracked.py").write_text("hello\n")
    assert "untracked.py" in capture_inventory(tmp_path)["files"]


@pytest.mark.parametrize("observe", [False, True])
@pytest.mark.asyncio
async def test_cli_observation_keeps_ndjson_and_off_creates_no_harness_artifacts(tmp_path, monkeypatch, capsys, observe):
    from codenova.__main__ import _run_prompt
    from codenova.permissions import PermissionMode
    from codenova import client as client_module

    monkeypatch.chdir(tmp_path)
    client = FakeClient()
    monkeypatch.setattr(client_module, "create_client", lambda provider: client)
    async def resolve(provider):
        return None
    monkeypatch.setattr(client_module, "resolve_context_window", resolve)
    provider = ProviderConfig("test", "anthropic", "http://localhost", "test")
    config = AppConfig([provider], harness=HarnessConfig(enabled=observe, trigger="observe" if observe else "off"))
    await _run_prompt(config, PermissionMode.DEFAULT, None, "inspect", "stream-json")
    captured = capsys.readouterr()
    lines = [json.loads(line) for line in captured.out.splitlines()]
    assert any(line["type"] == "result" for line in lines)
    evidence_paths = list(tmp_path.glob(".codenova/harness/runs/*/evidence.json"))
    assert len(evidence_paths) == (1 if observe else 0)
    if observe:
        assert json.loads(evidence_paths[0].read_text(encoding="utf-8"))["outcome"] == "not_run"


@pytest.mark.asyncio
async def test_unsupported_execution_mode_fails_before_model_call():
    from codenova.__main__ import _run_prompt
    from codenova.permissions import PermissionMode
    config = AppConfig([], harness=HarnessConfig(enabled=True, trigger="explicit"))
    with pytest.raises(ConfigError, match="--harness-check"):
        await _run_prompt(config, PermissionMode.DEFAULT, None, "fix bug")
