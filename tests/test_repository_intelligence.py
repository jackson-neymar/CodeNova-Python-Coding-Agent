from __future__ import annotations

from pathlib import Path

import pytest

from codenova.repository import RepositoryIndex, RepositoryIntelligence
from codenova.tools import create_default_registry
from codenova.tools.repository import (
    DependencyParams,
    FindReferences,
    FindSymbol,
    GetDependencies,
    GetRepoMap,
    ReferenceParams,
    RepoSearch,
    SearchParams,
    SymbolParams,
)


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    package = tmp_path / "pkg"
    tests = tmp_path / "tests"
    package.mkdir()
    tests.mkdir()
    (package / "models.py").write_text(
        "class Base:\n"
        "    pass\n\n"
        "class User:\n"
        "    def __init__(self, name: str):\n"
        "        self.name = name\n",
        encoding="utf-8",
    )
    (package / "service.py").write_text(
        "from .models import Base, User\n\n"
        "def normalize_name(value: str) -> str:\n"
        "    return value.strip().lower()\n\n"
        "class UserService(Base):\n"
        "    def create_user(self, raw_name: str) -> User:\n"
        "        clean_name = normalize_name(raw_name)\n"
        "        return User(clean_name)\n",
        encoding="utf-8",
    )
    (tests / "test_service.py").write_text(
        "from pkg.service import UserService\n\n"
        "def test_create_user():\n"
        "    user = UserService().create_user(' Alice ')\n"
        "    assert user.name == 'alice'\n",
        encoding="utf-8",
    )
    (tmp_path / "widget.ts").write_text(
        "export class Widget {}\n"
        "export function renderWidget(value: Widget) { return value; }\n",
        encoding="utf-8",
    )
    return tmp_path


def test_python_symbols_and_generic_language_fallback(sample_repo: Path) -> None:
    index = RepositoryIndex(sample_repo)
    index.ensure_current()

    create_user = index.find_symbols("create_user")
    assert len(create_user) == 1
    assert create_user[0].qualified_name == "UserService.create_user"
    assert create_user[0].kind == "method"
    assert index.find_symbols("Widget")[0].path == "widget.ts"
    assert index.find_symbols("renderWidget")[0].kind == "function"


def test_graph_contains_calls_imports_inheritance_and_test_edges(sample_repo: Path) -> None:
    index = RepositoryIndex(sample_repo)
    index.ensure_current()
    kinds = {relation.kind for relation in index.relations}

    assert {"contains", "calls", "imports", "inherits", "tests"} <= kinds
    roots, dependencies = index.dependencies("UserService.create_user", depth=1)
    assert [root.qualified_name for root in roots] == ["UserService.create_user"]
    targets = {index.symbols[relation.target].name for _, relation in dependencies}
    assert {"normalize_name", "User"} <= targets


def test_hybrid_search_uses_text_graph_and_traceback(sample_repo: Path) -> None:
    index = RepositoryIndex(sample_repo)
    hits = index.search(
        "AttributeError while creating user at pkg/service.py:8 in create_user"
    )

    assert hits[0].symbol.path == "pkg/service.py"
    create_hit = next(hit for hit in hits if hit.symbol.name == "create_user")
    assert create_hit.bm25 > 0
    assert create_hit.stack == 1
    assert create_hit.graph > 0


def test_index_rebuilds_after_source_changes(sample_repo: Path) -> None:
    index = RepositoryIndex(sample_repo)
    index.ensure_current()
    assert not index.find_symbols("delete_user")

    service = sample_repo / "pkg" / "service.py"
    service.write_text(
        service.read_text(encoding="utf-8")
        + "\ndef delete_user(user_id: int) -> None:\n    pass\n",
        encoding="utf-8",
    )

    assert index.find_symbols("delete_user")[0].path == "pkg/service.py"


@pytest.mark.asyncio
async def test_repository_tools_share_index_and_return_structured_results(sample_repo: Path) -> None:
    service = RepositoryIntelligence()
    find_symbol = FindSymbol(service)
    find_references = FindReferences(service)
    dependencies = GetDependencies(service)

    symbol_result = await find_symbol.execute(SymbolParams(name="normalize_name", path=str(sample_repo)))
    reference_result = await find_references.execute(
        ReferenceParams(symbol="normalize_name", path=str(sample_repo))
    )
    dependency_result = await dependencies.execute(
        DependencyParams(symbol="create_user", depth=2, path=str(sample_repo))
    )

    assert not symbol_result.is_error
    assert "pkg/service.py:3 [function]" in symbol_result.output
    assert "pkg/service.py:8 [calls]" in reference_result.output
    assert "--calls--> normalize_name" in dependency_result.output


@pytest.mark.asyncio
async def test_repo_search_obeys_token_budget(sample_repo: Path) -> None:
    result = await RepoSearch().execute(SearchParams(
        query="create user normalize name service",
        max_tokens=128,
        path=str(sample_repo),
    ))

    assert not result.is_error
    assert len(result.output) <= 128 * 4
    assert "score=" in result.output
    assert "pkg/service.py" in result.output


@pytest.mark.asyncio
async def test_repo_map_is_query_focused_and_budgeted(sample_repo: Path) -> None:
    result = await GetRepoMap().execute(SearchParams(
        query="UserService create_user",
        max_tokens=256,
        path=str(sample_repo),
    ))

    assert not result.is_error
    assert len(result.output) <= 256 * 4
    assert "indexed_files=4" in result.output
    assert "UserService" in result.output
    assert "--calls-->" in result.output


@pytest.mark.asyncio
async def test_repository_tools_report_invalid_root(tmp_path: Path) -> None:
    result = await FindSymbol().execute(SymbolParams(
        name="anything", path=str(tmp_path / "missing")
    ))
    assert result.is_error
    assert "repository path" in result.output


def test_default_registry_exposes_repository_intelligence_tools() -> None:
    registry = create_default_registry()
    expected = {
        "RepoSearch", "FindSymbol", "FindReferences", "GetDependencies", "GetRepoMap",
    }
    assert expected <= {tool.name for tool in registry.list_tools()}
