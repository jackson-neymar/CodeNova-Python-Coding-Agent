"""Reviewed P2 proposal protocol, behavioral contrasts, composition and adoption.

No task answers or generated shell scripts enter the execution configuration.
Single-task support is recorded but never promoted to reusable experience here.
"""
from .compiler import HarnessCompiler
from .models import HarnessPatch, HarnessSpec


def propose(task: dict, baseline: dict) -> list[HarnessPatch]:
    evidence = ("baseline:behavior", "baseline:verification")
    patches = [HarnessPatch(
        scope="general", problem=f"Baseline repeated searches: {baseline['metrics']['repeated_searches']}",
        evidence_ids=evidence, hypothesis="Avoiding identical searches reduces redundant repository work without losing acceptance.",
        changes={"prompt_fragments": ("avoid-repeat-search-v1",)},
        expected_behavior="Fewer repeated searches", falsification="No reduction or worse fixed-check results",
        applicability="Repository search tasks", added_cost="One reviewed prompt fragment")]
    text = task["goal"] + str(baseline.get("verification", {}))
    if "traceback" in text.lower() or ".py" in text.lower() or "python" in text.lower():
        patches.append(HarnessPatch(
            scope="domain", problem="Python task may require traceback and symbol localization",
            evidence_ids=evidence, hypothesis="Traceback-first localization reduces searches before the first source read.",
            changes={"repository_strategy": "traceback_then_symbol_then_references"},
            expected_behavior="Earlier source localization", falsification="No earlier read or worse fixed-check results",
            applicability="Python tasks with file or traceback evidence", added_cost="One reviewed tool guidance policy"))
    return patches


def candidate(base: HarnessSpec, patch: HarnessPatch) -> HarnessSpec:
    if len(patch.changes) != 1 or set(patch.changes) - {"prompt_fragments", "repository_strategy", "repo_search_max_tokens"}:
        raise ValueError("P2 proposals may change one reviewed strategy only")
    # Validate normally; model_copy(update=...) would bypass strict validation.
    spec = HarnessSpec.model_validate({**base.model_dump(), **patch.changes, "id": patch.scope + "-v1"})
    HarnessCompiler().compile(spec)
    return spec


def eligible(run: dict) -> bool:
    return (run.get("status") == "completed" and run.get("usage_complete", False)
            and run.get("acceptance") == "pass" and bool(run.get("patch_hash")))


def contrast(baseline: dict, run: dict, patch: HarnessPatch) -> dict:
    before, after = baseline["metrics"], run["metrics"]
    key = "repeated_searches" if patch.scope == "general" else "searches_before_read"
    observed = after[key] < before[key]
    supported = eligible(run) and observed
    return {"scope": patch.scope, "hypothesis": patch.hypothesis, "evidence_ids": list(patch.evidence_ids),
            "changes": patch.model_dump(mode="json")["changes"], "metric": key,
            "before": before[key], "after": after[key], "behavior_observed": observed,
            "baseline_acceptance": baseline["acceptance"], "candidate_acceptance": run["acceptance"],
            "token_delta": run.get("used_tokens", 0) - baseline.get("used_tokens", 0),
            "supported": supported, "limitation": "Single-task evidence; no automatic experience promotion."}


def compose(base: HarnessSpec, patches: list[HarnessPatch], reports: list[dict]) -> tuple[HarnessSpec, list[dict]]:
    data, decisions = base.model_dump(), []
    for patch, report in zip(patches, reports):
        keep = report["supported"]
        decisions.append({"scope": patch.scope, "retained": keep,
                          "reason": "Fixed checks pass and predicted behavior observed" if keep else "Insufficient behavioral or verification support"})
        if keep:
            data.update(patch.changes)
    # IDs do not manufacture a new intervention when a configuration is unchanged.
    data["id"] = "composed-v1"
    return HarnessSpec.model_validate(data), decisions


def strategy_key(spec: HarnessSpec) -> dict:
    return spec.model_dump(exclude={"id"})


def adopt(runs: dict[str, dict]) -> dict:
    available = [(name, run) for name, run in runs.items() if eligible(run)]
    if not available:
        return {"run_id": "baseline", "success": False,
                "reason": "No fully verified result; retain baseline artifact for inspection", "promote": False}
    base = runs["baseline"]
    # Prefer the public baseline on equivalent evidence. A passing candidate may
    # still deliver a fix independently of whether its harness gained support.
    best = "baseline" if eligible(base) else available[0][0]
    for name, run in available:
        chosen = runs[best]
        if (run["metrics"]["repeated_searches"] < chosen["metrics"]["repeated_searches"]
                and run.get("used_tokens", 0) <= chosen.get("used_tokens", 0)):
            best = name
    return {"run_id": best, "success": True, "reason": "Fixed acceptance passed; baseline preferred without measured benefit", "promote": False}
