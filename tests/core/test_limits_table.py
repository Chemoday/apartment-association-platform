"""The table "All limits" of docs/API.md section 0 names every limit (owner decision, backend task
018): a constant, a server setting or a building setting whose name has `PER_` (so many per
something) or ends with `_COOLDOWN`. A row names the limit, its file and its value, so a limit
that is added, moved or changed without the table fails here."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = re.compile(r"(^|_)PER_|_COOLDOWN$")


def _number(node: ast.expr | None) -> int | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return node.value
    if isinstance(node, ast.Call):  # Field(default=...) and IntSetting(key, default=...)
        for keyword in node.keywords:
            if keyword.arg == "default":
                return _number(keyword.value)
    return None


def _limits_in(path: Path) -> dict[str, int | None]:
    """Module-level names, and the fields of a class Settings."""
    found: dict[str, int | None] = {}
    tree = ast.parse(path.read_text())
    bodies = [tree.body] + [
        node.body
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "Settings"
    ]
    for body in bodies:
        for node in body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target, value = node.targets[0], node.value
            elif isinstance(node, ast.AnnAssign):
                target, value = node.target, node.value
            else:
                continue
            if isinstance(target, ast.Name) and NAME.search(target.id) and target.id.isupper():
                found[target.id] = _number(value)
    return found


def _limits() -> dict[tuple[str, str], int | None]:
    limits = {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        for name, value in _limits_in(path).items():
            limits[(name, path.relative_to(ROOT).as_posix())] = value
    return limits


def _rows() -> list[str]:
    text = (ROOT / "docs" / "API.md").read_text()
    table = text.split("### All limits", 1)[1].split("\n### ", 1)[0]
    return [line for line in table.splitlines() if line.startswith("| `")]


def test_the_scan_finds_the_limits() -> None:
    limits = _limits()
    assert limits[("POSTS_PER_HOUR", "src/modules/communication/policies.py")] == 60
    assert limits[("FILES_USER_MB_PER_DAY", "src/core/config.py")] == 20
    assert limits[("REPORTS_PER_APARTMENT_PER_DAY", "src/modules/issues/settings.py")] == 3
    assert ("THREAD_NOTICE_COOLDOWN", "src/modules/notifications/policies.py") in limits


def test_every_limit_is_in_the_table_with_its_file_and_value() -> None:
    rows = _rows()
    missing = []
    for (name, path), value in _limits().items():
        matching = [row for row in rows if f"`{name}`" in row and f"`{path}`" in row]
        cells = [[cell.strip() for cell in row.split("|")] for row in matching]
        if not matching or (value is not None and str(value) not in {c[2] for c in cells}):
            missing.append(f"{name} ({path}) = {value}")
    assert not missing, "add or correct rows of docs/API.md 'All limits': " + ", ".join(missing)


def test_every_row_of_the_table_is_a_limit_of_the_code() -> None:
    """A row whose limit was removed or renamed goes too (rows of other limits are allowed only
    when their name is in the file they name)."""
    for row in _rows():
        name = row.split("`")[1]
        path = re.search(r"`(src/[^`]+\.py)`", row)
        assert path is not None, row
        assert re.search(rf"\b{name}\b", (ROOT / path.group(1)).read_text()), row
