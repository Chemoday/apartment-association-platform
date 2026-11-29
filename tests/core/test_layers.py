"""The three layers keep their direction (docs/ARCHITECTURE.md section 1, issue #205): core imports
no module, neither a module nor a plugin imports the assembly layer, and a module never reads
another module's tables through its models. Every import counts, also one inside a function.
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
