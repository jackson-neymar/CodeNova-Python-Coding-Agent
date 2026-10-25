from __future__ import annotations

import ast
import math
import re
import threading
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from codenova.tools.base import SKIP_DIRS


SOURCE_SUFFIXES = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".java", ".go",
    ".rs", ".c", ".cc", ".cpp", ".h", ".hpp", ".cs", ".rb", ".php",
}
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[\u4e00-\u9fff]")
_TRACEBACK_RE = re.compile(r"(?P<path>[\w./\\-]+\.[A-Za-z0-9]+)(?::(?P<line>\d+))?")


def _tokens(text: str) -> list[str]:
    """Split prose, paths and camelCase identifiers into search terms."""
    terms: list[str] = []
    for token in _TOKEN_RE.findall(text):
        split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", token.replace("_", " ")).lower().split()
        terms.extend(split)
        if len(split) > 1 and "_" not in token:
            terms.append(token.lower())
    return terms


@dataclass(slots=True)
class Symbol:
    id: str
    name: str
    qualified_name: str
    kind: str
    path: str
    line: int
    end_line: int
    signature: str
    text: str = ""

    @property
    def token_cost(self) -> int:
        return max(8, (len(self.text) + len(self.signature) + 3) // 4)


@dataclass(slots=True, frozen=True)
class Relation:
    source: str
    target: str
    kind: str
    path: str
    line: int


@dataclass(slots=True, frozen=True)
class Reference:
    target: str
    source: str
    path: str
    line: int
    kind: str
    expression: str


@dataclass(slots=True)
class SearchHit:
    symbol: Symbol
    score: float
    bm25: float
    graph: float
    stack: float
    recent: float
    test_relation: float


@dataclass(slots=True)
class _Usage:
    source: str
    name: str
    path: str
    line: int
    kind: str
    expression: str


@dataclass(slots=True)
class _Import:
    source: str
    module: str
    name: str | None
    level: int
    path: str
    line: int


class _PythonCollector(ast.NodeVisitor):
    def __init__(self, path: str, source: str, module_id: str) -> None:
        self.path = path
        self.source = source
        self.lines = source.splitlines()
        self.module_id = module_id
        self.scope: list[Symbol] = []
        self.symbols: list[Symbol] = []
        self.usages: list[_Usage] = []
        self.imports: list[_Import] = []
        self.contains: list[tuple[str, str]] = []

    @property
    def owner(self) -> str:
        return self.scope[-1].id if self.scope else self.module_id

    def _expression(self, node: ast.AST) -> str:
        line_number = getattr(node, "lineno", 0)
        end_line = getattr(node, "end_lineno", line_number)
        if line_number and line_number == end_line and line_number <= len(self.lines):
            line = self.lines[line_number - 1]
            start = getattr(node, "col_offset", 0)
            end = getattr(node, "end_col_offset", len(line))
            return line[start:end].strip()
        return (getattr(node, "id", "") or getattr(node, "attr", "") or "").strip()

    def _usage(self, name: str, node: ast.AST, kind: str) -> None:
        if not name:
            return
        self.usages.append(_Usage(
            source=self.owner,
            name=name,
            path=self.path,
            line=getattr(node, "lineno", 1),
            kind=kind,
            expression=self._expression(node)[:160],
        ))

    def _qualified_name(self, name: str) -> str:
        return ".".join([*(item.name for item in self.scope), name])

    def _add_symbol(self, node: ast.AST, name: str, kind: str, signature: str) -> Symbol:
        qualified = self._qualified_name(name)
        symbol = Symbol(
            id=f"{self.path}::{qualified}",
            name=name,
            qualified_name=qualified,
            kind=kind,
            path=self.path,
            line=getattr(node, "lineno", 1),
            end_line=getattr(node, "end_lineno", getattr(node, "lineno", 1)),
            signature=signature,
            text=ast.get_source_segment(self.source, node) or "",
        )
        self.symbols.append(symbol)
        self.contains.append((self.owner, symbol.id))
        return symbol

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        bases = [ast.unparse(base) for base in node.bases]
        suffix = f"({', '.join(bases)})" if bases else ""
        symbol = self._add_symbol(node, node.name, "class", f"class {node.name}{suffix}")
        for base in node.bases:
            name = _terminal_name(base)
            if name:
                self.usages.append(_Usage(
                    source=symbol.id,
                    name=name,
                    path=self.path,
                    line=getattr(base, "lineno", node.lineno),
                    kind="inherits",
                    expression=self._expression(base)[:160],
                ))
        self.scope.append(symbol)
        for child in node.body:
            self.visit(child)
        self.scope.pop()

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
        signature = f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"
        symbol = self._add_symbol(node, node.name, "method" if self.scope and self.scope[-1].kind == "class" else "function", signature)
        self.scope.append(symbol)
        for child in node.body:
            self.visit(child)
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = _terminal_name(node.func)
        if name:
            self._usage(name, node.func, "calls")
        for arg in node.args:
            self.visit(arg)
        for keyword in node.keywords:
            self.visit(keyword.value)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self._usage(node.id, node, "references")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load):
            self._usage(node.attr, node, "references")
        self.visit(node.value)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.append(_Import(self.owner, alias.name, None, 0, self.path, node.lineno))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            self.imports.append(_Import(
                self.owner, node.module or "", alias.name, node.level,
                self.path, node.lineno,
            ))


def _terminal_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


_GENERIC_PATTERNS = (
    ("class", re.compile(r"^\s*(?:export\s+)?(?:public\s+|private\s+|abstract\s+)*(?:class|interface|struct|enum|trait)\s+([A-Za-z_]\w*)")),
    ("function", re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(?:function|func|fn)\s+([A-Za-z_]\w*)\s*[<(]")),
    ("function", re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>")),
    ("method", re.compile(r"^\s*(?:(?:public|private|protected|static|async|virtual|override)\s+)*(?:[A-Za-z_][\w<>,.?\[\]]*\s+)?([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:\{|=>)")),
)


class RepositoryIndex:
    """A lightweight symbol graph and hybrid retriever for one repository."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.symbols: dict[str, Symbol] = {}
        self.by_name: dict[str, list[str]] = defaultdict(list)
        self.relations: list[Relation] = []
        self._relation_keys: set[tuple[str, str, str, str, int]] = set()
        self.references: list[Reference] = []
        self.outgoing: dict[str, list[Relation]] = defaultdict(list)
        self.incoming: dict[str, list[Relation]] = defaultdict(list)
        self.adjacency: dict[str, set[str]] = defaultdict(set)
        self.file_sources: dict[str, str] = {}
        self.file_symbols: dict[str, list[str]] = defaultdict(list)
        self._documents: dict[str, Counter[str]] = {}
        self._document_lengths: dict[str, int] = {}
        self._document_frequency: Counter[str] = Counter()
        self._fingerprint: tuple[tuple[str, int, int], ...] = ()
        self._touches: Counter[str] = Counter()
        self._lock = threading.RLock()

    def ensure_current(self) -> None:
        with self._lock:
            files = list(self._source_files())
            fingerprint = tuple(
                (str(path.relative_to(self.root)), path.stat().st_mtime_ns, path.stat().st_size)
                for path in files
            )
            if fingerprint != self._fingerprint:
                self._build(files, fingerprint)

    def _source_files(self) -> Iterable[Path]:
        if not self.root.exists() or not self.root.is_dir():
            return []
        result: list[Path] = []
        for path in self.root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in SOURCE_SUFFIXES:
                continue
            relative = path.relative_to(self.root)
            if any(part in SKIP_DIRS or part.startswith(".") for part in relative.parts[:-1]):
                continue
            try:
                if path.stat().st_size <= 1_500_000:
                    result.append(path)
            except OSError:
                continue
        return sorted(result)

    def _reset(self) -> None:
        self.symbols.clear()
        self.by_name.clear()
        self.relations.clear()
        self._relation_keys.clear()
        self.references.clear()
        self.outgoing.clear()
        self.incoming.clear()
        self.adjacency.clear()
        self.file_sources.clear()
        self.file_symbols.clear()
        self._documents.clear()
        self._document_lengths.clear()
        self._document_frequency.clear()

    def _build(self, files: list[Path], fingerprint: tuple[tuple[str, int, int], ...]) -> None:
        self._reset()
        usages: list[_Usage] = []
        imports: list[_Import] = []
        module_ids: dict[str, str] = {}

        for path in files:
            rel = path.relative_to(self.root).as_posix()
            try:
                source = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            self.file_sources[rel] = source
            module = Symbol(
                id=f"{rel}::__module__", name=Path(rel).stem,
                qualified_name=rel, kind="module", path=rel, line=1,
                end_line=max(1, len(source.splitlines())), signature=f"module {rel}",
                text="\n".join(source.splitlines()[:80]),
            )
            self._register_symbol(module)
            module_ids[rel] = module.id

            if path.suffix.lower() in {".py", ".pyi"}:
                try:
                    tree = ast.parse(source, filename=rel)
                except SyntaxError:
                    self._parse_generic(rel, source, module.id)
                    continue
                collector = _PythonCollector(rel, source, module.id)
                collector.visit(tree)
                for symbol in collector.symbols:
                    self._register_symbol(symbol)
                for parent, child in collector.contains:
                    self._add_relation(parent, child, "contains", rel, self.symbols[child].line)
                usages.extend(collector.usages)
                imports.extend(collector.imports)
            else:
                self._parse_generic(rel, source, module.id)

        self._resolve_usages(usages)
        self._resolve_imports(imports, module_ids)
        self._link_tests_and_sources(module_ids)
        self._build_documents()
        self._fingerprint = fingerprint

    def _register_symbol(self, symbol: Symbol) -> None:
        if symbol.id in self.symbols:
            return
        self.symbols[symbol.id] = symbol
        self.by_name[symbol.name.lower()].append(symbol.id)
        self.file_symbols[symbol.path].append(symbol.id)

    def _parse_generic(self, rel: str, source: str, module_id: str) -> None:
        lines = source.splitlines()
        seen: set[tuple[str, int]] = set()
        for line_no, line in enumerate(lines, 1):
            for kind, pattern in _GENERIC_PATTERNS:
                match = pattern.match(line)
                if not match:
                    continue
                name = match.group(1)
                if (name, line_no) in seen or name in {"if", "for", "while", "switch", "catch"}:
                    continue
                seen.add((name, line_no))
                symbol = Symbol(
                    id=f"{rel}::{name}@{line_no}", name=name,
                    qualified_name=name, kind=kind, path=rel, line=line_no,
                    end_line=line_no, signature=line.strip()[:240], text=line,
                )
                self._register_symbol(symbol)
                self._add_relation(module_id, symbol.id, "contains", rel, line_no)
                break

    def _add_relation(self, source: str, target: str, kind: str, path: str, line: int) -> None:
        if source == target or source not in self.symbols or target not in self.symbols:
            return
        relation = Relation(source, target, kind, path, line)
        key = (source, target, kind, path, line)
        if key in self._relation_keys:
            return
        self._relation_keys.add(key)
        self.relations.append(relation)
        self.outgoing[source].append(relation)
        self.incoming[target].append(relation)
        self.adjacency[source].add(target)
        self.adjacency[target].add(source)

    def _resolve_usages(self, usages: list[_Usage]) -> None:
        seen_refs: set[tuple[str, str, int, str]] = set()
        for usage in usages:
            candidates = self.by_name.get(usage.name.lower(), [])
            if not candidates:
                continue
            source_symbol = self.symbols.get(usage.source)
            same_file = [item for item in candidates if self.symbols[item].path == usage.path]
            if same_file:
                candidates = same_file
                if source_symbol:
                    owner_prefix = source_symbol.qualified_name.rsplit(".", 1)[0]
                    same_scope = [
                        item for item in candidates
                        if self.symbols[item].qualified_name.rsplit(".", 1)[0] == owner_prefix
                    ]
                    if same_scope:
                        candidates = same_scope
            elif len(candidates) > 8:
                candidates = candidates[:8]
            for target in candidates:
                key = (usage.source, target, usage.line, usage.kind)
                if key in seen_refs:
                    continue
                seen_refs.add(key)
                self.references.append(Reference(
                    target=target, source=usage.source, path=usage.path,
                    line=usage.line, kind=usage.kind, expression=usage.expression,
                ))
                self._add_relation(usage.source, target, usage.kind, usage.path, usage.line)

    def _module_names(self, rel: str) -> set[str]:
        path = Path(rel)
        parts = list(path.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        names = {".".join(parts)}
        if parts:
            names.add(parts[-1])
        return {name for name in names if name}

    def _resolve_imports(self, imports: list[_Import], module_ids: dict[str, str]) -> None:
        module_lookup: dict[str, str] = {}
        for rel, symbol_id in module_ids.items():
            for name in self._module_names(rel):
                module_lookup[name] = symbol_id
        for item in imports:
            module_name = item.module
            if item.level:
                current = list(Path(item.path).with_suffix("").parts[:-1])
                keep = max(0, len(current) - item.level + 1)
                module_name = ".".join([*current[:keep], *([item.module] if item.module else [])])
            module_target = module_lookup.get(module_name)
            target = module_target
            if item.name and item.name != "*":
                named = self.by_name.get(item.name.lower(), [])
                if module_target:
                    module_path = self.symbols[module_target].path
                    matching = [candidate for candidate in named if self.symbols[candidate].path == module_path]
                    if matching:
                        target = matching[0]
                elif len(named) == 1:
                    target = named[0]
                else:
                    nested = module_lookup.get(f"{module_name}.{item.name}".strip("."))
                    target = nested
            if target:
                self._add_relation(item.source, target, "imports", item.path, item.line)
                self.references.append(Reference(
                    target, item.source, item.path, item.line, "imports",
                    f"{module_name}.{item.name}" if item.name else module_name,
                ))

    def _link_tests_and_sources(self, module_ids: dict[str, str]) -> None:
        source_stems: dict[str, list[str]] = defaultdict(list)
        test_modules: list[tuple[str, str]] = []
        for rel, symbol_id in module_ids.items():
            stem = Path(rel).stem.lower()
            if stem.startswith("test_") or "/tests/" in f"/{rel}":
                test_modules.append((rel, symbol_id))
            else:
                source_stems[stem].append(symbol_id)
        for rel, test_id in test_modules:
            stem = Path(rel).stem.lower()
            expected = stem[5:] if stem.startswith("test_") else stem
            for target in source_stems.get(expected, []):
                self._add_relation(test_id, target, "tests", rel, 1)

    def _build_documents(self) -> None:
        for symbol in self.symbols.values():
            content = " ".join([
                symbol.path.replace("/", " "), symbol.name, symbol.qualified_name,
                symbol.kind, symbol.signature, symbol.text,
            ])
            counts = Counter(_tokens(content))
            self._documents[symbol.id] = counts
            self._document_lengths[symbol.id] = sum(counts.values()) or 1
            self._document_frequency.update(counts.keys())

    def find_symbols(self, name: str, max_results: int = 20) -> list[Symbol]:
        self.ensure_current()
        query = name.lower().strip()
        exact = [
            symbol.id for symbol in self.symbols.values()
            if symbol.name.lower() == query or symbol.qualified_name.lower() == query
            or symbol.id.lower() == query
        ]
        if exact:
            matches = [self.symbols[item] for item in exact[:max_results]]
            self.touch(symbol.path for symbol in matches)
            return matches
        remaining = [
            symbol.id for symbol in self.symbols.values()
            if query in symbol.name.lower() or query in symbol.qualified_name.lower()
        ]
        matches = [self.symbols[item] for item in remaining[:max_results]]
        self.touch(symbol.path for symbol in matches)
        return matches

    def resolve_symbol(self, name: str) -> list[Symbol]:
        matches = self.find_symbols(name, max_results=50)
        lowered = name.lower()
        exact = [
            symbol for symbol in matches
            if symbol.name.lower() == lowered or symbol.qualified_name.lower() == lowered
            or symbol.id.lower() == lowered
        ]
        return exact or matches

    def touch(self, paths: Iterable[str]) -> None:
        for path in set(paths):
            self._touches[path] += 1

    def _bm25(self, query_terms: list[str]) -> dict[str, float]:
        total = len(self._documents)
        if not total or not query_terms:
            return {item: 0.0 for item in self.symbols}
        avg_len = sum(self._document_lengths.values()) / total
        scores: dict[str, float] = {}
        for symbol_id, counts in self._documents.items():
            length = self._document_lengths[symbol_id]
            score = 0.0
            for term in query_terms:
                frequency = counts.get(term, 0)
                if not frequency:
                    continue
                document_frequency = self._document_frequency.get(term, 0)
                inverse = math.log(1 + (total - document_frequency + 0.5) / (document_frequency + 0.5))
                score += inverse * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * length / avg_len))
            scores[symbol_id] = score
        return scores

    def _page_rank(self, seeds: dict[str, float], iterations: int = 16) -> dict[str, float]:
        nodes = list(self.symbols)
        if not nodes:
            return {}
        positive = {key: value for key, value in seeds.items() if value > 0}
        total_seed = sum(positive.values())
        if total_seed:
            preference = {node: positive.get(node, 0.0) / total_seed for node in nodes}
        else:
            preference = {node: 1.0 / len(nodes) for node in nodes}
        rank = dict(preference)
        damping = 0.85
        for _ in range(iterations):
            next_rank = {node: (1 - damping) * preference[node] for node in nodes}
            dangling = sum(rank[node] for node in nodes if not self.adjacency.get(node))
            for node in nodes:
                neighbors = self.adjacency.get(node)
                if not neighbors:
                    continue
                share = damping * rank[node] / len(neighbors)
                for neighbor in neighbors:
                    next_rank[neighbor] += share
            if dangling:
                for node in nodes:
                    next_rank[node] += damping * dangling * preference[node]
            rank = next_rank
        return rank

    def _stack_scores(self, query: str) -> dict[str, float]:
        scores: dict[str, float] = defaultdict(float)
        for match in _TRACEBACK_RE.finditer(query):
            raw_path = match.group("path").replace("\\", "/")
            line = int(match.group("line")) if match.group("line") else None
            for symbol in self.symbols.values():
                if not (symbol.path == raw_path or symbol.path.endswith("/" + raw_path)):
                    continue
                if line is None:
                    value = 0.65
                elif symbol.line <= line <= symbol.end_line:
                    value = 1.0
                else:
                    value = 1 / (1 + min(abs(symbol.line - line), abs(symbol.end_line - line)) / 20)
                scores[symbol.id] = max(scores[symbol.id], value)
        return scores

    def search(self, query: str, limit: int = 100) -> list[SearchHit]:
        self.ensure_current()
        terms = _tokens(query)
        bm25 = self._bm25(terms)
        bm25_max = max(bm25.values(), default=0.0) or 1.0
        normalized_bm25 = {key: value / bm25_max for key, value in bm25.items()}
        stack = self._stack_scores(query)
        seeds = {
            key: normalized_bm25.get(key, 0.0) + 1.5 * stack.get(key, 0.0)
            for key in self.symbols
        }
        graph = self._page_rank(seeds)
        graph_max = max(graph.values(), default=0.0) or 1.0
        recent_max = max(self._touches.values(), default=0) or 1
        query_mentions_test = any(term in {"test", "tests", "pytest", "unittest"} or term.startswith("test_") for term in terms)

        hits: list[SearchHit] = []
        for symbol_id, symbol in self.symbols.items():
            recent = self._touches.get(symbol.path, 0) / recent_max
            test_score = 0.0
            relations = [*self.outgoing.get(symbol_id, []), *self.incoming.get(symbol_id, [])]
            if any(relation.kind == "tests" for relation in relations):
                test_score = 1.0 if query_mentions_test else 0.35
            score = (
                0.55 * normalized_bm25.get(symbol_id, 0.0)
                + 0.25 * graph.get(symbol_id, 0.0) / graph_max
                + 0.10 * stack.get(symbol_id, 0.0)
                + 0.05 * recent
                + 0.05 * test_score
            )
            hits.append(SearchHit(
                symbol, score, normalized_bm25.get(symbol_id, 0.0),
                graph.get(symbol_id, 0.0) / graph_max,
                stack.get(symbol_id, 0.0), recent, test_score,
            ))
        hits.sort(key=lambda hit: (-hit.score, hit.symbol.path, hit.symbol.line))
        selected = hits[:limit]
        self.touch(hit.symbol.path for hit in selected[:10])
        return selected

    def get_references(self, name: str, max_results: int = 100) -> tuple[list[Symbol], list[Reference]]:
        targets = self.resolve_symbol(name)
        target_ids = {symbol.id for symbol in targets}
        references = [reference for reference in self.references if reference.target in target_ids]
        references.sort(key=lambda item: (item.path, item.line, item.kind))
        self.touch([*(symbol.path for symbol in targets), *(item.path for item in references)])
        return targets, references[:max_results]

    def dependencies(self, name: str, depth: int) -> tuple[list[Symbol], list[tuple[int, Relation]]]:
        roots = self.resolve_symbol(name)
        root_ids = {symbol.id for symbol in roots}
        queue = deque((item, 0) for item in root_ids)
        seen = set(root_ids)
        result: list[tuple[int, Relation]] = []
        while queue:
            current, current_depth = queue.popleft()
            if current_depth >= depth:
                continue
            for relation in self.outgoing.get(current, []):
                if relation.kind == "contains":
                    continue
                result.append((current_depth + 1, relation))
                if relation.target not in seen:
                    seen.add(relation.target)
                    queue.append((relation.target, current_depth + 1))
        self.touch(self.symbols[item].path for item in seen if item in self.symbols)
        return roots, result

    def snippet(self, symbol: Symbol, context_lines: int = 2, max_lines: int = 50) -> str:
        source = self.file_sources.get(symbol.path, "")
        lines = source.splitlines()
        start = max(1, symbol.line - context_lines)
        end = min(len(lines), symbol.end_line + context_lines, start + max_lines - 1)
        if not lines:
            return ""
        rendered = [f"{number:>5} | {lines[number - 1]}" for number in range(start, end + 1)]
        if symbol.end_line + context_lines > end:
            rendered.append("      | ...")
        return "\n".join(rendered)


class RepositoryIntelligence:
    """Own and reuse repository indexes across all repository tools."""

    def __init__(self) -> None:
        self._indexes: dict[Path, RepositoryIndex] = {}
        self._lock = threading.Lock()

    def get(self, path: str | Path) -> RepositoryIndex:
        root = Path(path).resolve()
        if not root.exists():
            raise FileNotFoundError(path)
        if not root.is_dir():
            raise NotADirectoryError(path)
        with self._lock:
            if root not in self._indexes:
                self._indexes[root] = RepositoryIndex(root)
            return self._indexes[root]
