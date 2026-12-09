"""P1 risk tests: actual content replay, isolation, cancellation and recovery."""
import asyncio
import json
from pathlib import Path

import pytest

from codenova.conversation import ConversationManager
from codenova.harness.compiler import HarnessCompiler
from codenova.harness.controller import BudgetClient, HarnessController
from codenova.harness.factory import ProbeAgentFactory
from codenova.harness.models import HarnessSpec, TaskEnvelope, VerificationContract
from codenova.harness.workspace import ProbeWorkspace, SnapshotError, git
from codenova.permissions import DangerousCommandDetector, PathSandbox, PermissionChecker, RuleEngine
from codenova.tools.base import StreamEnd, TextDelta, ToolCallComplete


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    for name in ("a.py", "deleted.py", "staged-delete.py"):
        (root / name).write_text("original\n")
    (root / ".gitignore").write_text(".venv/\n")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "base")
    (root / "a.py").write_text("staged\n")
    git(root, "add", "a.py")
    (root / "a.py").write_text("unstaged\n")
    (root / "deleted.py").unlink()
    git(root, "rm", "staged-delete.py")
    (root / "new.bin").write_bytes(b"\x00\xff\x80")
    (root / ".venv").mkdir()
    (root / ".venv" / "dependency").write_text("do not share")
    return root


def test_dirty_index_untracked_and_deletions_are_replayed_without_shared_git(repository, tmp_path):
    before = git(repository, "status", "--porcelain")
    workspace = ProbeWorkspace(tmp_path / "task")
    workspace.capture(repository)
    a, b = workspace.create("baseline"), workspace.create("general")
    for root in (a, b):
        assert (root / "a.py").read_text() == "unstaged\n"
        assert git(root, "show", ":a.py") == git(repository, "show", ":a.py")
        assert not (root / "deleted.py").exists()
        assert not (root / "staged-delete.py").exists()
        assert (root / "new.bin").read_bytes() == b"\x00\xff\x80"
        assert not (root / ".venv").exists()
        assert (root / ".git").is_dir()
        assert not (root / ".git" / "objects" / "info" / "alternates").exists()
        assert git(root, "status", "--porcelain") == before
    (a / "a.py").write_text("candidate\n")
    git(a, "config", "candidate.value", "one")
    assert (b / "a.py").read_text() == "unstaged\n"
    assert git(repository, "status", "--porcelain") == before
    assert workspace.source_unchanged()
    (repository / "new.bin").write_bytes(b"user edit")
    assert not workspace.source_unchanged()
    with pytest.raises(FileExistsError):
        workspace.create("baseline")


def test_tampering_and_unsafe_run_names_are_rejected(repository, tmp_path):
    workspace = ProbeWorkspace(tmp_path / "task")
    snapshot = workspace.capture(repository)
    with pytest.raises(SnapshotError):
        workspace.create("../outside")
    (workspace.directory / "blobs" / snapshot.files[0].sha256).write_bytes(b"tampered")
    with pytest.raises(SnapshotError, match="hash mismatch"):
        workspace.create("probe")


def test_unsupported_index_flags_are_rejected_without_touching_source(repository, tmp_path):
    (repository / "intent.py").write_text("pending")
    git(repository, "add", "-N", "intent.py")
    before = git(repository, "status", "--porcelain")
    with pytest.raises(SnapshotError, match="Intent-to-add"):
        ProbeWorkspace(tmp_path / "snapshot").capture(repository)
    assert git(repository, "status", "--porcelain") == before


def test_non_git_copy_excludes_runtime_and_dependencies(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "a.py").write_text("hello")
    workspace = ProbeWorkspace(root / ".codenova" / "harness" / "task")
    workspace.capture(root)
    assert (workspace.create("copy") / "a.py").read_text() == "hello"
    assert workspace.source_unchanged()


class Client:
    def __init__(self):
        self.prompts = []

    async def stream(self, conversation, system="", tools=None):
        self.prompts.append(str(conversation.history))
        yield TextDelta("done")
        yield StreamEnd("end_turn", input_tokens=10, output_tokens=5)


def factory(root, client_factory=Client):
    checker = PermissionChecker(DangerousCommandDetector(), PathSandbox(str(root)), RuleEngine())
    conversation = ConversationManager()
    conversation.add_user_message("fix task")
    return ProbeAgentFactory(client_factory=client_factory, protocol="anthropic",
                             permission_checker=checker, conversation=conversation,
                             instructions="fixed constraints", memory="frozen memory")


@pytest.mark.asyncio
async def test_factory_binds_relative_tools_and_does_not_share_state(repository, tmp_path):
    workspace = ProbeWorkspace(tmp_path / "task")
    workspace.capture(repository)
    runtime = HarnessCompiler().compile(HarnessSpec())
    builder = factory(repository)
    a = builder.create(workspace.create("a"), runtime, {})
    b = builder.create(workspace.create("b"), runtime, {})
    assert a.agent.registry is not b.agent.registry
    assert a.agent.client is not b.agent.client
    assert a.agent.memory_manager is None and a.agent._consolidator is None
    assert a.agent.hook_engine is None and a.agent._team_manager is None
    assert a.agent.registry.get("Agent") is None
    write = a.agent.registry.get("WriteFile")
    result = await write.execute(write.params_model(file_path="local.txt", content="candidate"))
    assert not result.is_error
    assert (a.root / "local.txt").read_text() == "candidate"
    assert not (repository / "local.txt").exists() and not (b.root / "local.txt").exists()
    escaped = await write.execute(write.params_model(file_path=str(b.root / "escape.txt"), content="escape"))
    assert escaped.is_error
    assert a.agent.permission_checker.check(write, {"file_path": str(b.root / "escape.txt")}).effect == "deny"
    a.conversation.add_user_message("private")
    assert all(message.content != "private" for message in b.conversation.history)
    async for _ in a.agent.run(a.conversation):
        pass
    assert "frozen memory" in a.agent.client.prompts[0]
    assert a.agent.registry.get("Bash").environment != b.agent.registry.get("Bash").environment


def controller(repository, tmp_path, **limits):
    control = HarnessController(tmp_path / "control")
    snapshot = control.workspace.capture(repository)
    contract = VerificationContract()
    task = TaskEnvelope(task_id="task", goal="fix", started_at="2026-12-07T00:00:00Z",
                        repo_identity=str(repository), base_commit=snapshot.base_commit,
                        snapshot_hash=snapshot.content_hash, instructions_hash="instructions",
                        conversation_hash="conversation", model_config_hash="model", environment_hash="env",
                        permission_policy_hash="permissions", verification_contract_hash=contract.content_hash)
    control.initialize(task, contract, **limits)
    return control


@pytest.mark.asyncio
async def test_controller_persists_run_and_recovers_without_replaying(repository, tmp_path):
    control = controller(repository, tmp_path)
    runtime = HarnessCompiler().compile(HarnessSpec())
    assert await control.execute("baseline", runtime, factory(repository), component_hash="components") == "completed"
    assert control.manifest["state"] == "BASELINED"
    assert control.manifest["budget"]["used_tokens"] == 15
    with pytest.raises(ValueError, match="cannot be replayed"):
        await control.execute("baseline", runtime, factory(repository), component_hash="components")
    changed = factory(repository)
    changed.memory = "another candidate's memory"
    with pytest.raises(ValueError, match="changed during task"):
        await control.execute("general", runtime, changed, component_hash="components")
    control.manifest["runs"]["baseline"]["status"] = "running"  # Crash after effects, before commit.
    control._save()
    recovered = HarnessController(control.directory)
    recovered.recover(model_config_hash="model", environment_hash="env", permission_policy_hash="permissions", component_hash="components")
    assert recovered.manifest["runs"]["baseline"]["status"] == "uncertain"
    assert recovered.manifest["runs"]["baseline"]["acceptance"] == "not_run"
    with pytest.raises(SnapshotError, match="fingerprint"):
        recovered.recover(model_config_hash="changed", environment_hash="env", permission_policy_hash="permissions", component_hash="components")


@pytest.mark.asyncio
async def test_cancelled_execution_is_retained_and_not_replayed(repository, tmp_path):
    started = asyncio.Event()
    class BlockingClient:
        async def stream(self, *args, **kwargs):
            started.set()
            await asyncio.Event().wait()
            yield TextDelta("unreachable")
    control = controller(repository, tmp_path)
    task = asyncio.create_task(control.execute("baseline", HarnessCompiler().compile(HarnessSpec()),
                                              factory(repository, BlockingClient), component_hash="components"))
    await asyncio.wait_for(started.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    manifest = json.loads(control.manifest_path.read_text(encoding="utf-8"))
    assert manifest["state"] == "CANCELLED"
    assert manifest["runs"]["baseline"]["status"] == "uncertain"
    assert Path(manifest["runs"]["baseline"]["workspace"]).exists()


@pytest.mark.asyncio
async def test_cancellation_drains_tools_started_during_model_stream(repository, tmp_path):
    started, stopped = asyncio.Event(), asyncio.Event()
    class StreamingClient:
        async def stream(self, *args, **kwargs):
            yield ToolCallComplete("read-1", "ReadFile", {"file_path": "a.py"})
            await asyncio.Event().wait()
    builder = factory(repository, StreamingClient)
    original_create = builder.create
    def create(*args, **kwargs):
        execution = original_create(*args, **kwargs)
        async def delayed_read(params):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        execution.agent.registry.get("ReadFile").execute = delayed_read
        return execution
    builder.create = create
    control = controller(repository, tmp_path)
    task = asyncio.create_task(control.execute("baseline", HarnessCompiler().compile(HarnessSpec()),
                                              builder, component_hash="components"))
    await asyncio.wait_for(started.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_budget_exhaustion_stops_new_executions(repository, tmp_path):
    control = controller(repository, tmp_path, total_tokens=1)
    runtime = HarnessCompiler().compile(HarnessSpec())
    assert await control.execute("baseline", runtime, factory(repository), component_hash="components") == "budget_exhausted"
    assert control.manifest["state"] == "BUDGET_EXHAUSTED"
    assert control.manifest["budget"]["used_tokens"] == 15
    with pytest.raises(ValueError, match="terminal"):
        await control.execute("general", runtime, factory(repository), component_hash="components")


@pytest.mark.asyncio
async def test_cache_tokens_share_budget_and_block_next_model_call():
    class CachedClient:
        async def stream(self):
            yield StreamEnd("end_turn", input_tokens=2, output_tokens=3, cache_read=8, cache_creation=7)
    client = BudgetClient(CachedClient(), 15)
    async for _ in client.stream():
        pass
    assert client.used == 20
    with pytest.raises(RuntimeError, match="budget exhausted"):
        async for _ in client.stream():
            pass


def test_permission_rules_are_frozen_and_mutable_state_is_separate(repository, tmp_path):
    from codenova.permissions.rules import Rule
    from codenova.tools import create_default_registry
    rules = tmp_path / "rules.yaml"
    engine = RuleEngine(local_rules_path=rules)
    engine.append_local_rule(Rule("Bash", "restricted-command", "deny"))
    checker = PermissionChecker(DangerousCommandDetector(), PathSandbox(str(repository)), engine)
    registry = create_default_registry()
    registry.disable("WriteFile")
    builder = ProbeAgentFactory(client_factory=Client, protocol="anthropic", permission_checker=checker,
                                conversation=ConversationManager(), tool_registry=registry)
    registry.enable("WriteFile")
    engine.append_local_rule(Rule("Bash", "restricted-command", "allow"))
    workspace = ProbeWorkspace(tmp_path / "snapshot")
    workspace.capture(repository)
    runtime = HarnessCompiler().compile(HarnessSpec())
    a, b = [builder.create(workspace.create(n), runtime, {}) for n in ("a", "b")]
    assert not a.agent.registry.is_enabled("WriteFile")
    assert not b.agent.registry.is_enabled("WriteFile")
    assert a.agent.permission_checker.check(a.agent.registry.get("Bash"), {"command": "restricted-command"}).effect == "deny"
    a.agent.permission_checker.add_session_allow("Bash", "private-command")
    assert not b.agent.permission_checker._check_session_allowed("Bash", "private-command")


def test_illegal_transitions_and_parallel_controllers_are_rejected(repository, tmp_path):
    control = controller(repository, tmp_path)
    with pytest.raises(ValueError, match="Invalid transition"):
        control.transition("ADOPTED")
    other = HarnessController(control.directory)
    with control._exclusive():
        with pytest.raises(RuntimeError, match="active"):
            with other._exclusive():
                pass
    control.transition("INVALIDATED", "User changed acceptance criteria")
    with pytest.raises(ValueError, match="Terminal"):
        control.transition("BASELINED")
