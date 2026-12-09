"""Construct a fresh, deliberately restricted main Agent for each probe."""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from codenova.agent import Agent
from codenova.client import LLMClient
from codenova.conversation import ConversationManager
from codenova.permissions.checker import Decision, PermissionChecker
from codenova.permissions.sandbox import PathSandbox
from codenova.runtime import ExecutionJournal
from codenova.tools import ToolRegistry, create_default_registry
from codenova.tools.base import Tool, ToolResult
from codenova.tools.impl.tool_search import ToolSearchTool

from .compiler import HarnessRuntime
from .models import content_hash


class ProbePermissionChecker(PermissionChecker):
    """Keep frozen parent rules, while hard-denying file escapes even in bypass mode."""

    def check(self, tool, arguments):
        for key in ("file_path", "path", "root", "cwd", "directory"):
            value = arguments.get(key)
            if isinstance(value, str) and value:
                path = Path(value).expanduser()
                if not path.is_absolute():
                    path = self.sandbox.project_root / path
                if not path.resolve().is_relative_to(self.sandbox.project_root):
                    return Decision("deny", "Probe paths must stay inside this candidate")
        return super().check(tool, arguments)


class FrozenRules:
    def __init__(self, engine):
        self.tiers = copy.deepcopy(engine._load_tiers())

    def evaluate(self, tool_name, content):
        for tier in self.tiers:
            for rule in reversed(tier):
                if rule.matches(tool_name, content):
                    return rule.effect
        return None


class RootedTool(Tool):
    """Bind paths at execution too, independent of cwd and permission mode."""
    def __init__(self, tool: Tool, root: Path):
        self.inner, self.root = tool, root
        for key in ("name", "description", "params_model", "category", "is_concurrency_safe", "should_defer"):
            setattr(self, key, getattr(tool, key))

    async def execute(self, params):
        changes = {}
        for key in ("file_path", "path"):
            if hasattr(params, key):
                path = Path(getattr(params, key)).expanduser()
                if not path.is_absolute():
                    path = self.root / path
                if not path.resolve().is_relative_to(self.root):
                    return ToolResult("Permission denied: path escapes candidate", True)
                changes[key] = str(path)
        if self.name == "Glob" and (".." in Path(params.pattern).parts or Path(params.pattern).is_absolute()):
            return ToolResult("Permission denied: glob escapes candidate", True)
        return await self.inner.execute(params.model_copy(update=changes))


@dataclass
class ProbeExecution:
    agent: Agent
    conversation: ConversationManager
    root: Path


class ProbeAgentFactory:
    def __init__(self, *, client_factory: Callable[[], LLMClient], protocol: str,
                 permission_checker: PermissionChecker, conversation: ConversationManager,
                 instructions: str = "", memory: str = "", max_iterations: int = 20,
                 context_window: int = 200_000, tool_registry: ToolRegistry | None = None):
        if max_iterations < 1:
            raise ValueError("Probe execution requires a finite iteration limit")
        if permission_checker.sandbox_enabled:
            raise ValueError("OS sandbox must be rebound to the probe before enabling its automatic permissions")
        if conversation.env_injected or conversation.ltm_injected:
            raise ValueError("Use task-start conversation without execution environment or memory anchors")
        self.client_factory = client_factory
        self.protocol = protocol
        self.checker = copy.deepcopy(permission_checker)
        self.checker.rule_engine = FrozenRules(permission_checker.rule_engine)
        self.conversation = copy.deepcopy(conversation)
        self.instructions, self.memory = instructions, memory
        self.max_iterations, self.context_window = max_iterations, context_window
        self.allowed_tools = (frozenset(tool.name for tool in tool_registry.list_tools()
                                        if tool_registry.is_enabled(tool.name))
                              if tool_registry is not None else None)

    @property
    def context_hash(self) -> str:
        return content_hash({
            "conversation": asdict(self.conversation), "instructions": self.instructions,
            "memory": self.memory, "protocol": self.protocol,
            "max_iterations": self.max_iterations, "context_window": self.context_window,
            "permission_mode": self.checker.mode.value,
            "rules": [[asdict(rule) for rule in tier] for tier in self.checker.rule_engine.tiers],
            "deny_write": [str(p) for p in self.checker.sandbox._deny_write],
            "session_allowed": sorted(self.checker._session_allowed),
            "allowed_tools": sorted(self.allowed_tools) if self.allowed_tools is not None else None,
        })

    def create(self, root: Path, runtime: HarnessRuntime, context: dict[str, str]) -> ProbeExecution:
        root = Path(root).resolve()
        checker = copy.deepcopy(self.checker)
        checker.__class__ = ProbePermissionChecker
        old_root = checker.sandbox.project_root
        denied = []
        for path in checker.sandbox._deny_write:
            denied.append(str(root / path.relative_to(old_root)) if path.is_relative_to(old_root) else str(path))
        checker.sandbox = PathSandbox(str(root), deny_write=denied)
        # Temp directories belonging to other candidates are not allowed roots.
        checker.sandbox._allowed_roots = [root]
        checker.plan_file_path = ""
        registry = create_default_registry()
        for tool in registry.list_tools():
            if tool.name != "Bash":
                registry.register(RootedTool(tool, root))
        registry.register(ToolSearchTool(registry, protocol=self.protocol))
        if self.allowed_tools is not None:
            for tool in registry.list_tools():
                if tool.name not in self.allowed_tools:
                    registry.disable(tool.name)
        state = root / ".codenova" / "probe"
        temporary, cache = state / "tmp", state / "cache"
        temporary.mkdir(parents=True, exist_ok=True)
        cache.mkdir(parents=True, exist_ok=True)
        bash = registry.get("Bash")
        bash.work_dir = str(root)
        bash.environment = {"TMP": str(temporary), "TEMP": str(temporary), "TMPDIR": str(temporary),
                            "XDG_CACHE_HOME": str(cache), "PIP_CACHE_DIR": str(cache / "pip"),
                            "PYTHONPYCACHEPREFIX": str(cache / "pycache")}
        agent = Agent(self.client_factory(), registry, self.protocol, work_dir=str(root),
                      max_iterations=self.max_iterations, permission_checker=checker,
                      context_window=self.context_window, instructions_content=self.instructions,
                      runtime_journal=ExecutionJournal(state / "journal.jsonl"), harness_runtime=runtime,
                      read_only_memory_content=self.memory)
        agent.harness_context = dict(context)
        conversation = copy.deepcopy(self.conversation)
        # Regenerate environment and memory anchors against this root, not a parent session.
        conversation.env_injected = False
        conversation.ltm_injected = False
        return ProbeExecution(agent, conversation, root)
