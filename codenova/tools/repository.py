from __future__ import annotations

from collections import defaultdict

from pydantic import BaseModel, Field

from codenova.repository import RepositoryIndex, RepositoryIntelligence
from codenova.repository.index import SearchHit, Symbol
from codenova.tools.base import Tool, ToolResult


class SearchParams(BaseModel):
    query: str = Field(description="Issue, error, traceback, or code concept to search for")
    max_tokens: int = Field(default=4000, ge=128, le=32000, description="Approximate output token budget")
    path: str = Field(default=".", description="Repository root")


class SymbolParams(BaseModel):
    name: str = Field(description="Symbol name, qualified name, or partial name")
    path: str = Field(default=".", description="Repository root")
    max_results: int = Field(default=20, ge=1, le=200)


class ReferenceParams(BaseModel):
    symbol: str = Field(description="Symbol name or qualified name")
    path: str = Field(default=".", description="Repository root")
    max_results: int = Field(default=100, ge=1, le=500)


class DependencyParams(BaseModel):
    symbol: str = Field(description="Symbol name or qualified name")
    depth: int = Field(default=1, ge=1, le=5, description="Number of outgoing graph hops")
    max_tokens: int = Field(default=3000, ge=128, le=32000)
    path: str = Field(default=".", description="Repository root")


def _index_or_error(service: RepositoryIntelligence, path: str) -> tuple[RepositoryIndex | None, ToolResult | None]:
    try:
        index = service.get(path)
        index.ensure_current()
        return index, None
    except (FileNotFoundError, NotADirectoryError):
        return None, ToolResult(output=f"Error: repository path not found or not a directory: {path}", is_error=True)
    except OSError as exc:
        return None, ToolResult(output=f"Error indexing repository: {exc}", is_error=True)


def _symbol_line(symbol: Symbol) -> str:
    location = f"{symbol.path}:{symbol.line}"
    return f"{location} [{symbol.kind}] {symbol.signature}"


def _bounded_join(header: str, sections: list[str], max_tokens: int) -> str:
    max_chars = max_tokens * 4
    output = header[:max_chars]
    for section in sections:
        addition = f"\n\n{section}"
        if len(output) + len(addition) > max_chars:
            remaining = max_chars - len(output)
            if remaining > 40:
                output += addition[:remaining - 16] + "\n... [truncated]"
            break
        output += addition
    return output


class RepoSearch(Tool):
    name = "RepoSearch"
    description = (
        "Search a repository with BM25, a symbol graph, traceback proximity, recent context, "
        "and test/source relationships. Returns ranked code snippets within a token budget."
    )
    params_model = SearchParams
    category = "read"
    is_concurrency_safe = True

    def __init__(self, service: RepositoryIntelligence | None = None) -> None:
        self.service = service or RepositoryIntelligence()

    async def execute(self, params: SearchParams) -> ToolResult:
        index, error = _index_or_error(self.service, params.path)
        if error or index is None:
            return error  # type: ignore[return-value]
        hits = index.search(params.query)
        useful = [hit for hit in hits if hit.score > 0]
        if not useful:
            return ToolResult(output="No relevant symbols found.")

        # Budget-aware greedy selection. Penalizing cost avoids one large class
        # crowding several precise functions out of the context window.
        candidates: list[tuple[float, SearchHit, str]] = []
        for hit in useful:
            snippet = index.snippet(hit.symbol)
            section = (
                f"{_symbol_line(hit.symbol)}\n"
                f"score={hit.score:.3f} (bm25={hit.bm25:.3f}, graph={hit.graph:.3f}, "
                f"stack={hit.stack:.3f}, recent={hit.recent:.3f}, test={hit.test_relation:.3f})\n"
                f"{snippet}"
            )
            estimated_tokens = max(1, len(section) // 4)
            candidates.append((hit.score / math_sqrt(estimated_tokens), hit, section))
        candidates.sort(key=lambda item: (-item[0], -item[1].score))

        selected: list[tuple[SearchHit, str]] = []
        occupied: dict[str, list[tuple[int, int]]] = defaultdict(list)
        used = 30
        for _, hit, section in candidates:
            symbol = hit.symbol
            # Nested class/function snippets can almost completely overlap.
            if any(symbol.line >= start and symbol.end_line <= end for start, end in occupied[symbol.path]):
                continue
            cost = max(1, len(section) // 4)
            if used + cost > params.max_tokens:
                continue
            selected.append((hit, section))
            occupied[symbol.path].append((symbol.line, symbol.end_line))
            used += cost
        if not selected:
            selected.append((candidates[0][1], candidates[0][2]))
        selected.sort(key=lambda item: (-item[0].score, item[0].symbol.path, item[0].symbol.line))
        header = f"Repository search: {len(selected)} selected / {len(useful)} relevant symbols"
        return ToolResult(output=_bounded_join(header, [section for _, section in selected], params.max_tokens))


def math_sqrt(value: int) -> float:
    # Kept local to avoid exposing retrieval policy through the index API.
    return value ** 0.5


class FindSymbol(Tool):
    name = "FindSymbol"
    description = "Find class, function, method, and module definitions by symbol or qualified name."
    params_model = SymbolParams
    category = "read"
    is_concurrency_safe = True

    def __init__(self, service: RepositoryIntelligence | None = None) -> None:
        self.service = service or RepositoryIntelligence()

    async def execute(self, params: SymbolParams) -> ToolResult:
        index, error = _index_or_error(self.service, params.path)
        if error or index is None:
            return error  # type: ignore[return-value]
        symbols = index.find_symbols(params.name, params.max_results)
        if not symbols:
            return ToolResult(output=f"No symbol found for: {params.name}")
        return ToolResult(output="\n".join(_symbol_line(symbol) for symbol in symbols))


class FindReferences(Tool):
    name = "FindReferences"
    description = "Find calls, imports, inheritance edges, and identifier references to a symbol."
    params_model = ReferenceParams
    category = "read"
    is_concurrency_safe = True

    def __init__(self, service: RepositoryIntelligence | None = None) -> None:
        self.service = service or RepositoryIntelligence()

    async def execute(self, params: ReferenceParams) -> ToolResult:
        index, error = _index_or_error(self.service, params.path)
        if error or index is None:
            return error  # type: ignore[return-value]
        targets, references = index.get_references(params.symbol, params.max_results)
        if not targets:
            return ToolResult(output=f"No symbol found for: {params.symbol}")
        lines = ["Definitions:", *[f"- {_symbol_line(symbol)}" for symbol in targets], "", "References:"]
        if not references:
            lines.append("- none")
        else:
            for reference in references:
                owner = index.symbols.get(reference.source)
                owner_name = owner.qualified_name if owner else reference.source
                lines.append(
                    f"- {reference.path}:{reference.line} [{reference.kind}] "
                    f"in {owner_name}: {reference.expression}"
                )
        return ToolResult(output="\n".join(lines))


class GetDependencies(Tool):
    name = "GetDependencies"
    description = "Expand outgoing calls, imports, inheritance, and test dependencies from a symbol by graph depth."
    params_model = DependencyParams
    category = "read"
    is_concurrency_safe = True

    def __init__(self, service: RepositoryIntelligence | None = None) -> None:
        self.service = service or RepositoryIntelligence()

    async def execute(self, params: DependencyParams) -> ToolResult:
        index, error = _index_or_error(self.service, params.path)
        if error or index is None:
            return error  # type: ignore[return-value]
        roots, dependencies = index.dependencies(params.symbol, params.depth)
        if not roots:
            return ToolResult(output=f"No symbol found for: {params.symbol}")
        sections = ["Roots:\n" + "\n".join(f"- {_symbol_line(symbol)}" for symbol in roots)]
        if dependencies:
            lines = []
            seen: set[tuple[int, str, str, str]] = set()
            for depth, relation in dependencies:
                key = (depth, relation.source, relation.target, relation.kind)
                if key in seen:
                    continue
                seen.add(key)
                source = index.symbols[relation.source]
                target = index.symbols[relation.target]
                lines.append(
                    f"- depth={depth} {source.qualified_name} --{relation.kind}--> "
                    f"{target.qualified_name} ({target.path}:{target.line})"
                )
            sections.append("Dependencies:\n" + "\n".join(lines))
        else:
            sections.append("Dependencies:\n- none")
        return ToolResult(output=_bounded_join("Dependency graph", sections, params.max_tokens))


class GetRepoMap(Tool):
    name = "GetRepoMap"
    description = "Return a query-focused repository map of signatures and one-hop symbol relationships within a token budget."
    params_model = SearchParams
    category = "read"
    is_concurrency_safe = True

    def __init__(self, service: RepositoryIntelligence | None = None) -> None:
        self.service = service or RepositoryIntelligence()

    async def execute(self, params: SearchParams) -> ToolResult:
        index, error = _index_or_error(self.service, params.path)
        if error or index is None:
            return error  # type: ignore[return-value]
        hits = index.search(params.query, limit=80)
        if not hits:
            return ToolResult(output="Repository contains no indexed source symbols.")

        grouped: dict[str, list[SearchHit]] = defaultdict(list)
        for hit in hits:
            if hit.symbol.kind != "module":
                grouped[hit.symbol.path].append(hit)
        sections: list[str] = []
        for path, path_hits in sorted(
            grouped.items(), key=lambda item: -max(hit.score for hit in item[1])
        ):
            lines = [f"{path}  score={max(hit.score for hit in path_hits):.3f}"]
            selected_ids = {hit.symbol.id for hit in path_hits[:12]}
            for hit in path_hits[:12]:
                lines.append(f"  L{hit.symbol.line} [{hit.symbol.kind}] {hit.symbol.signature}")
            edges: list[str] = []
            for symbol_id in selected_ids:
                for relation in index.outgoing.get(symbol_id, []):
                    if relation.kind == "contains":
                        continue
                    target = index.symbols[relation.target]
                    edges.append(
                        f"  {index.symbols[symbol_id].qualified_name} --{relation.kind}--> "
                        f"{target.qualified_name} ({target.path}:{target.line})"
                    )
            if edges:
                lines.extend(dict.fromkeys(edges))
            sections.append("\n".join(lines))
        header = (
            f"Repository map for: {params.query}\n"
            f"indexed_files={len(index.file_sources)} indexed_symbols={len(index.symbols)}"
        )
        return ToolResult(output=_bounded_join(header, sections, params.max_tokens))
