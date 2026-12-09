"""Non-interactive explicit round; ordinary and observe entrypoints stay separate."""
from __future__ import annotations

import json
import platform
import sys
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path


async def run_explicit(config, permission_mode, prompt: str, output_format: str, commands: tuple[str, ...],
                       protected_paths: tuple[str, ...] = ()):
    from codenova.client import create_client, resolve_context_window
    from codenova.config import ConfigError
    from codenova.conversation import ConversationManager
    from codenova.memory.instructions import load_instructions
    from codenova.permissions import DangerousCommandDetector, PathSandbox, PermissionChecker, RuleEngine
    from .compiler import FRAGMENTS
    from .controller import HarnessController
    from .factory import ProbeAgentFactory
    from .models import TaskEnvelope, VerificationContract, VerificationCheck, content_hash
    from .workspace import safe_path

    if not commands:
        raise ConfigError("Explicit harness requires --harness-check with a fixed local acceptance command")
    provider = config.providers[0]
    await resolve_context_window(provider)
    root = Path.cwd().resolve()
    for name in protected_paths:
        if not safe_path(root, name).is_file():
            raise ConfigError(f"Protected acceptance script does not exist: {name}")
    task_id = uuid.uuid4().hex
    control = HarnessController(root / ".codenova" / "harness" / "runs" / task_id)
    instructions = load_instructions(str(root))
    conversation = ConversationManager()
    conversation.add_user_message(prompt)
    checker = PermissionChecker(DangerousCommandDetector(), PathSandbox(str(root)), RuleEngine(
        user_rules_path=Path.home() / ".codenova" / "permissions.yaml",
        project_rules_path=root / ".codenova" / "permissions.yaml",
        local_rules_path=root / ".codenova" / "permissions.local.yaml"), mode=permission_mode)
    factory = ProbeAgentFactory(client_factory=lambda: create_client(provider), protocol=provider.protocol,
                                permission_checker=checker, conversation=conversation, instructions=instructions,
                                max_iterations=config.harness.per_execution_iterations,
                                context_window=provider.get_context_window())
    snapshot = control.workspace.capture(root)
    contract = VerificationContract(checks=tuple(VerificationCheck(
        id=f"check-{i}", command=command, cwd=".", source="user --harness-check") for i, command in enumerate(commands)),
        acceptance_criteria=(prompt,), protected_paths=protected_paths,
        limitations=("Fixed local checks cover only their declared behavior.",
                                                  "Original tests and test configuration are preserved during verification."))
    task = TaskEnvelope(task_id=task_id, goal=prompt, started_at=datetime.now(timezone.utc).isoformat(),
                        repo_identity=str(root), base_commit=snapshot.base_commit, snapshot_hash=snapshot.content_hash,
                        instructions_hash=content_hash(instructions), conversation_hash=content_hash(asdict(conversation)),
                        model_config_hash=content_hash({k: getattr(provider, k) for k in (
                            "protocol", "model", "base_url", "thinking", "context_window", "max_output_tokens")}),
                        environment_hash=content_hash({"python": sys.version, "platform": platform.platform()}),
                        permission_policy_hash=factory.context_hash, verification_contract_hash=contract.content_hash)
    control.initialize(task, contract, wall_seconds=config.harness.wall_seconds, total_tokens=config.harness.total_tokens)
    components = {str(path.relative_to(Path(__file__).parent)): content_hash(path.read_text(encoding="utf-8"))
                  for path in Path(__file__).parent.glob("*.py")}
    result = await control.improve(factory, component_hash=content_hash({"fragments": FRAGMENTS, "modules": components}),
                                   final_reserve_fraction=config.harness.final_reserve_fraction)
    summary = (f"Acceptance: {'pass' if result['adoption']['success'] else 'not passed'}; "
               f"selected: {result['adoption']['run_id']}; delivery: {result['delivery']['status']}")
    text = result["text"] + "\n" + summary
    if output_format == "stream-json":
        print(json.dumps({"type": "result", "result": text, "harness": result}, ensure_ascii=False))
    else:
        print(text)
    print(f"Harness evidence: {control.manifest_path}", file=sys.stderr)
    return {"duration_seconds": result["budget"]["elapsed_seconds"], "total_tokens": result["budget"]["used_tokens"]}
