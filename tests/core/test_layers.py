"""The three layers keep their direction (docs/ARCHITECTURE.md section 1, issue #205): core imports
no module, neither a module nor a plugin imports the assembly layer, and a module never reads
another module's tables through its models; modules use each other only through their public
files (section 2). Every import counts, also one inside a function.
Not covered: imports by name through importlib (the event registry, the settings loader and the
plugin loader), which read fixed lists of their own."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"

# Every router needs the current user: core/security.py asks property for it and auth whether the
# session is active (the one documented exception of core).
CORE_MAY_IMPORT = {"core/security.py": {"src.modules.property", "src.modules.auth"}}


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(_parsed(path)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _parsed(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _files(layer: str) -> list[Path]:
    return sorted((SRC / layer).rglob("*.py"))


def _under(name: str, package: str) -> bool:
    return name == package or name.startswith(f"{package}.")


def test_core_imports_no_module_and_not_the_assembly_layer() -> None:
    wrong = []
    for path in _files("core"):
        relative = path.relative_to(SRC).as_posix()
        allowed = CORE_MAY_IMPORT.get(relative, set())
        for name in _imports(path):
            if _under(name, "src.app") or _under(name, "src.main"):
                wrong.append(f"{relative}: {name}")
            elif _under(name, "src.modules") and not any(_under(name, a) for a in allowed):
                wrong.append(f"{relative}: {name}")
    assert wrong == []


def test_no_module_imports_the_assembly_layer() -> None:
    wrong = [
        f"{path.relative_to(SRC).as_posix()}: {name}"
        for path in _files("modules")
        for name in _imports(path)
        if _under(name, "src.app") or _under(name, "src.main")
    ]
    assert wrong == []


def test_no_module_imports_the_models_of_another_module() -> None:
    wrong = []
    for path in _files("modules"):
        own = path.relative_to(SRC / "modules").parts[0]
        for name in _imports(path):
            parts = name.split(".")
            if parts[:2] == ["src", "modules"] and len(parts) > 3 and parts[3] == "models":
                if parts[2] != own:
                    wrong.append(f"{path.relative_to(SRC).as_posix()}: {name}")
    assert wrong == []


# What a module offers the others (docs/ARCHITECTURE.md section 2). A service that grew into a
# package offers only what its `__init__.py` lists in `__all__`; its files stay private. A plain
# file offers what it defines. A name with a leading underscore is never offered. Reaching a
# private part through an attribute (`import src.modules.x.service`, then `.common`) is refused
# with every plain `import src...` (test_imports_are_absolute_and_name_the_module_they_use).
PUBLIC_FILES = ("service", "schemas", "events")


def _defined(path: Path) -> set[str]:
    """The names a file defines at its top level (not the ones it imports)."""
    names: set[str] = set()
    for node in _parsed(path).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.TypeAlias):
            names.add(node.name.id)
    return names


def _offered(module: str, public: str, name: str) -> bool:
    if name.startswith("_"):
        return False
    package = SRC / "modules" / module / public / "__init__.py"
    if not package.is_file():
        # A plain file offers what it defines, not what it imports from elsewhere.
        return name in _defined(SRC / "modules" / module / f"{public}.py")
    for node in _parsed(package).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            return name in ast.literal_eval(node.value)
    return False


def test_modules_use_each_other_only_through_service_schemas_and_events() -> None:
    wrong = []
    for path in _files("modules"):
        own = path.relative_to(SRC / "modules").parts[0]
        for node in ast.walk(_parsed(path)):
            if isinstance(node, ast.Import):
                targets = [(alias.name, []) for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                targets = [(node.module, [alias.name for alias in node.names])]
            else:
                continue
            for name, imported in targets:
                parts = name.split(".")
                if parts[:2] != ["src", "modules"] or len(parts) < 3 or parts[2] == own:
                    continue
                public = len(parts) == 4 and parts[3] in PUBLIC_FILES
                if not public or not all(_offered(parts[2], parts[3], i) for i in imported):
                    wrong.append(f"{path.relative_to(SRC).as_posix()}:{node.lineno} {name}")
    assert wrong == []


@pytest.mark.parametrize("layer", ["core", "modules", "plugins"])
def test_the_layer_has_files_to_check(layer: str) -> None:
    # A wrong path would make the checks above pass on nothing.
    assert len(_files(layer)) > 5


def test_imports_are_absolute_and_name_the_module_they_use() -> None:
    # A relative import, or `from src.modules import meters` and then `meters.models`, would slip
    # past the checks above, which read the dotted names.
    wrong = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(_parsed(path)):
            if isinstance(node, ast.ImportFrom) and (
                node.level > 0 or node.module in ("src", "src.modules")
            ):
                wrong.append(f"{path.relative_to(SRC).as_posix()}:{node.lineno}")
            # `import src.modules.meters` and then `src.modules.meters.models.X` reads the same
            # way past the checks (task 014, audit H-10): a project import always names its parts.
            if isinstance(node, ast.Import) and any(
                _under(alias.name, "src") for alias in node.names
            ):
                wrong.append(f"{path.relative_to(SRC).as_posix()}:{node.lineno}")
    assert wrong == []


DATABASE_LAYERS = ("sqlalchemy", "asyncpg", "src.core.database")


def _database_layer(name: str) -> bool:
    """The database, its driver, the engine of core, or the ORM models of any module."""
    return (
        any(_under(name, layer) for layer in DATABASE_LAYERS)
        or name.endswith(".models")
        or ".models." in name
    )


def test_plugins_have_no_database_access() -> None:
    """docs/ARCHITECTURE.md section 2: plugins get plain DTOs and never touch the database."""
    wrong = [
        f"{path.relative_to(SRC).as_posix()}: {name}"
        for path in _files("plugins")
        for name in _imports(path)
        if _database_layer(name)
    ]
    assert wrong == []


def test_policies_are_pure_python_without_the_database() -> None:
    """docs/ARCHITECTURE.md section 1: `policies.py` holds pure rules, unit-tested without a
    database: no SQLAlchemy, no session, no database layer of core."""
    policies = sorted(SRC.rglob("policies.py"))
    wrong = [
        f"{path.relative_to(SRC).as_posix()}: {name}"
        for path in policies
        for name in _imports(path)
        if _database_layer(name)
    ]
    assert len(policies) > 5  # a wrong path would make the check pass on nothing
    assert wrong == []


def test_plugins_import_neither_a_module_nor_the_assembly_layer() -> None:
    # Plugins receive plain DTOs of src/plugins/registry.py (docs/ARCHITECTURE.md section 2).
    wrong = [
        f"{path.relative_to(SRC).as_posix()}: {name}"
        for path in _files("plugins")
        for name in _imports(path)
        if _under(name, "src.modules") or _under(name, "src.app") or _under(name, "src.main")
    ]
    assert wrong == []
