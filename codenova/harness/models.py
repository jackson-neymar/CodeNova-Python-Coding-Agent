"""Immutable, strictly validated on-disk contracts. Never store credentials here."""
from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


def content_hash(value: object) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class ContractModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class HarnessConfig(ContractModel):
    enabled: bool = False
    trigger: Literal["off", "observe", "explicit", "on_failure"] = "off"
    total_tokens: int = Field(default=120000, ge=1)
    wall_seconds: int = Field(default=900, ge=1)
    per_execution_iterations: int = Field(default=20, ge=1)
    final_reserve_fraction: float = Field(default=0.25, gt=0, lt=1)


class HarnessSpec(ContractModel):
    schema_version: Literal[1] = 1
    id: str = "codenova-default-v1"
    prompt_fragments: tuple[str, ...] = ()
    repository_strategy: Literal["baseline", "traceback_then_symbol_then_references"] = "baseline"
    repo_search_max_tokens: int | None = Field(default=None, ge=1, le=32000)
    verification_policy: Literal["observe-only"] = "observe-only"
    recursive_harness_search: Literal[False] = False

    @property
    def content_hash(self) -> str:
        return content_hash(self)


class TaskEnvelope(ContractModel):
    schema_version: Literal[1] = 1
    task_id: str
    goal: str
    started_at: str
    repo_identity: str
    base_commit: str | None
    snapshot_hash: str
    instructions_hash: str
    conversation_hash: str
    model_config_hash: str
    environment_hash: str
    permission_policy_hash: str
    verification_contract_hash: str
    library_version: str = "unused-p0"


CheckStatus = Literal["pass", "fail", "partial", "not_run", "infrastructure_error"]


class VerificationCheck(ContractModel):
    id: str
    command: str
    cwd: str
    timeout_seconds: int = Field(default=120, ge=1, le=600)
    source: str


class VerificationContract(ContractModel):
    schema_version: Literal[1] = 1
    checks: tuple[VerificationCheck, ...] = ()
    acceptance_criteria: tuple[str, ...] = ()
    protected_paths: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ("P0 observe mode does not perform independent acceptance checks.",)

    @property
    def content_hash(self) -> str:
        return content_hash(self)


class CheckEvidence(ContractModel):
    check_id: str
    command: str
    cwd: str
    exit_code: int | None = None
    elapsed_seconds: float = 0.0
    status: CheckStatus = "not_run"
    output_artifact: str | None = None
    output_hash: str | None = None
    source: str = "agent-command; not independent acceptance"


class RunEvidence(ContractModel):
    schema_version: Literal[1] = 1
    run_id: str
    task_id: str
    harness_hash: str
    snapshot_hash: str
    verification_contract_hash: str
    model_config_hash: str
    environment_hash: str
    library_version: str = "unused-p0"
    journal_location: str
    execution_status: Literal["completed", "interrupted", "error"]
    outcome: CheckStatus = "not_run"
    checks: tuple[CheckEvidence, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    elapsed_seconds: float = 0.0
    tool_errors: int = 0
    compression_events: int = 0
    limitations: tuple[str, ...] = ()


class HarnessPatch(ContractModel):
    scope: Literal["general", "domain"]
    problem: str
    evidence_ids: tuple[str, ...]
    hypothesis: str
    changes: dict[str, str | int | tuple[str, ...]]
    expected_behavior: str
    falsification: str
    applicability: str
    added_cost: str
