"""Compile only reviewed policy fragments; permission and tool schemas stay fixed."""
from dataclasses import dataclass

from .models import HarnessSpec


FRAGMENTS = {
    "avoid-repeat-search-v1": "Before repeating a repository query, inspect its previous result. Refine the query or read the located file instead of repeating identical searches.",
    "locate-before-edit-v1": "Locate the relevant definitions and inspect references before editing. Verify the affected behavior after editing.",
    "traceback-first-v1": "For a Python traceback, locate its file and enclosing symbol first, then inspect references and related tests.",
}


@dataclass(frozen=True)
class HarnessRuntime:
    spec: HarnessSpec
    prompt_policy: str

    @property
    def content_hash(self) -> str:
        from .models import content_hash
        return content_hash({"spec": self.spec.model_dump(mode="json"), "prompt_policy": self.prompt_policy})

    def tool_arguments(self, name: str, arguments: dict) -> dict:
        result = dict(arguments)
        if name == "RepoSearch" and self.spec.repo_search_max_tokens is not None:
            requested = result.get("max_tokens", self.spec.repo_search_max_tokens)
            # Invalid arguments still reach schema validation rather than being silently repaired.
            if type(requested) is int:
                result["max_tokens"] = min(requested, self.spec.repo_search_max_tokens)
        return result


class HarnessCompiler:
    def compile(self, spec: HarnessSpec) -> HarnessRuntime:
        unknown = set(spec.prompt_fragments) - FRAGMENTS.keys()
        if unknown:
            raise ValueError(f"Unreviewed harness fragments: {sorted(unknown)}")
        fragments = [FRAGMENTS[key] for key in spec.prompt_fragments]
        if spec.repository_strategy == "traceback_then_symbol_then_references":
            fragments.append(FRAGMENTS["traceback-first-v1"])
        return HarnessRuntime(spec, "\n".join(dict.fromkeys(fragments)))
