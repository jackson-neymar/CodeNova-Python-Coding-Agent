"""Command observations are distinct from independent task acceptance."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from .models import CheckStatus, VerificationContract


def command_status(metadata: dict) -> CheckStatus:
    if metadata.get("status") in {"timeout", "infrastructure_error"}:
        return "infrastructure_error"
    code = metadata.get("exit_code")
    if type(code) is not int:
        return "not_run"
    if code in {126, 127, 9009}:
        return "infrastructure_error"
    # pytest uses exit 5 for zero collected tests; it is never a pass.
    return "pass" if code == 0 else "fail"


def acceptance_status(contract: VerificationContract, results: dict[str, CheckStatus]) -> CheckStatus:
    statuses = [results.get(check.id, "not_run") for check in contract.checks]
    if not statuses:
        return "not_run"
    if "fail" in statuses:
        return "fail"
    if "infrastructure_error" in statuses:
        return "infrastructure_error"
    if all(status == "pass" for status in statuses):
        return "pass"
    return "partial" if any(status == "pass" for status in statuses) else "not_run"


def protected_path(name: str, contract: VerificationContract) -> bool:
    path = Path(name)
    # Keep the original test suite, including conftest and test runner configuration.
    return (name in contract.protected_paths or any(p in {"tests", "test"} for p in path.parts)
            or path.name.startswith("test_") or path.name.endswith("_test.py")
            or path.name in {"conftest.py", "pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"})


async def verify(workspace, run_id: str, contract: VerificationContract, changes: list[dict],
                 directory: Path, remaining_seconds: float) -> dict:
    """Run the frozen checks outside the Agent on a fresh copy with original tests."""
    from codenova.tools.bash import Bash, Params
    from .delivery import apply_changes
    from .evidence import write_json
    from .models import CheckEvidence
    from .workspace import safe_path

    started = time.monotonic()
    root = workspace.create(f"verify-{run_id}")
    apply_changes(root, [c for c in changes if not protected_path(c["path"], contract)], directory / "patch-blobs")
    results, checks = {}, []
    for index, check in enumerate(contract.checks):
        elapsed = time.monotonic() - started
        available = remaining_seconds - elapsed
        if available < 1:
            break
        cwd = root if check.cwd in {"", "."} else safe_path(root, check.cwd)
        runner = Bash()
        runner.work_dir = str(cwd)
        temporary = root / ".codenova" / "verification"
        temporary.mkdir(parents=True, exist_ok=True)
        runner.environment = {"TMP": str(temporary), "TEMP": str(temporary), "TMPDIR": str(temporary),
                              "PYTHONPYCACHEPREFIX": str(temporary / "pycache")}
        result = await runner.execute(Params(command=check.command, timeout=max(1, min(check.timeout_seconds, int(available)))))
        status = command_status(result.metadata)
        artifact = directory / f"check-{index}.txt"
        artifact.write_text(result.output, encoding="utf-8")
        evidence = CheckEvidence(check_id=check.id, command=check.command, cwd=str(cwd),
                                 exit_code=result.metadata.get("exit_code"),
                                 elapsed_seconds=result.metadata.get("elapsed_seconds", 0.0), status=status,
                                 output_artifact=str(artifact), output_hash=hashlib.sha256(artifact.read_bytes()).hexdigest(),
                                 source=check.source)
        checks.append(evidence.model_dump(mode="json"))
        results[check.id] = status
    report = {"contract_hash": contract.content_hash, "outcome": acceptance_status(contract, results),
              "checks": checks, "protected_changes": [c["path"] for c in changes if protected_path(c["path"], contract)],
              "limitations": list(contract.limitations), "elapsed_seconds": time.monotonic() - started}
    write_json(directory / "verification.json", report)
    return report
