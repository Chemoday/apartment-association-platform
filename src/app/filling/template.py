"""The building template as a CSV file: written for a spreadsheet, read back from one.

docs/API.md section 1, "Filling the building of a new installation". Writing: UTF-8 with a byte
order mark, `;`, decimal commas, CRLF, every cell guarded against formulas, so the file opens
in a spreadsheet with Estonian settings as it is. Reading: the separator of the header line,
`;` or `,`, a byte order mark skipped, UTF-8 only.
"""

import csv
import io
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from src.app.filling.layout import COLUMNS, REQUIRED_COLUMNS, RowInput
from src.core.csv_safety import BOM, neutralize_formula

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_SHOWN = 10  # header names shown in one message
MAX_NAME = 32  # characters of one shown header name
MAX_ROWS = 10_000


def _plain(name: str) -> str:
    """A header name without case, whitespace, '-', '_' and invisible format characters (a
    zero-width space pasted from a web page)."""
    visible = "".join(c for c in name if unicodedata.category(c) != "Cf")
    return re.sub(r"[\s_\-]+", "", visible.casefold())


_KNOWN = {_plain(column): column for column in COLUMNS}


def shown(name: str) -> str:
    """A header name as it may be printed: printable only, at most MAX_NAME characters."""
    text = "".join(c if c.isprintable() else "?" for c in name)
    return text if len(text) <= MAX_NAME else text[: MAX_NAME - 1] + "..."


class FileProblem(StrEnum):
    """Why a file cannot be read as a template (docs/API.md section 1, `POST /setup/csv`)."""

    TOO_LARGE = "TOO_LARGE"
    NOT_UTF8 = "NOT_UTF8"
    TAB_SEPARATOR = "TAB_SEPARATOR"
    EMPTY = "EMPTY"
    BAD_HEADER = "BAD_HEADER"
    COLUMN_LIKE_KNOWN = "COLUMN_LIKE_KNOWN"
    EXTRA_COLUMNS = "EXTRA_COLUMNS"
    CELL_COUNT = "CELL_COUNT"
    CELL_TOO_LONG = "CELL_TOO_LONG"  # the wizard's limit of a row's cell (schemas.MAX_CELL_LENGTH)
    TOO_MANY_ROWS = "TOO_MANY_ROWS"
    UNREADABLE = "UNREADABLE"


class TemplateError(Exception):
    """The file as a whole cannot be read; the message is shown as `error: <message>`,
    `reason` and `row` (the spreadsheet row, None for the file) serve a front end."""

    def __init__(self, message: str, reason: FileProblem, row: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.row = row


@dataclass(frozen=True)
class TemplateRow:
    """One row to write, cells by column name (missing ones stay empty)."""

    cells: dict[str, str]


def write_template(rows: Iterable[TemplateRow]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    buffer.write(BOM)
    writer.writerow(COLUMNS)
    for row in rows:
        writer.writerow([neutralize_formula(row.cells.get(column, "")) for column in COLUMNS])
    return buffer.getvalue()


@dataclass(frozen=True)
class TemplateRead:
    rows: list[RowInput]
    ignored_columns: list[str]  # header cells of no known column, ignored (named in a warning)


def read_template(data: bytes) -> list[RowInput]:
    """The rows of the file; see read_template_report."""
    return read_template_report(data).rows


def read_template_report(data: bytes) -> TemplateRead:
    """The rows of the file (empty lines skipped), each with its spreadsheet row as `ref`.

    Raises TemplateError for a file that cannot be read as a template at all; a row with the
    wrong number of cells is a TemplateError too, because its cells cannot be named."""
    if len(data) > MAX_FILE_BYTES:
        raise TemplateError(
            f"the file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB", FileProblem.TOO_LARGE
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise TemplateError(
            'the file is not UTF-8: save it as "CSV UTF-8"', FileProblem.NOT_UTF8
        ) from None
    first_line = text.splitlines()[0] if text else ""
    if "\t" in first_line and ";" not in first_line and "," not in first_line:
        raise TemplateError(
            "row 1: the separator must be ; or , (this file uses tabs)",
            FileProblem.TAB_SEPARATOR,
            1,
        )
    delimiter = ";" if ";" in first_line else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise TemplateError("the file is empty", FileProblem.EMPTY) from None
    except csv.Error as error:
        raise TemplateError(f"row 1: {error}", FileProblem.UNREADABLE, 1) from None
    names = [cell.strip().lstrip(BOM) for cell in header]
    # A spreadsheet keeps a cleared column after the last one as an empty column on every line:
    # its empty header cells, and the same empty cells of each row, are not part of the file.
    width = len(names)
    while names and not names[-1]:
        names.pop()
    # Columns are found by name, without case; optional ones may be missing, others are ignored.
    # Names are compared without case, spaces, '-' and '_' ("Initial value" is initial_value), so
    # a column the chairman renamed a little is never ignored by mistake.
    keys = [_KNOWN.get(_plain(name), name.casefold()) for name in names]
    missing = [column for column in REQUIRED_COLUMNS if column not in keys]
    repeated = sorted({key for key in keys if key and keys.count(key) > 1 and key in COLUMNS})
    if missing or repeated:
        details = [
            *(
                ["missing: " + ", ".join(missing)]
                if 0 < len(missing) < len(REQUIRED_COLUMNS)
                else []
            ),
            *(["twice: " + ", ".join(repeated)] if repeated else []),
        ]
        raise TemplateError(
            "row 1: the header needs the columns "
            + ", ".join(REQUIRED_COLUMNS)
            + " and may have "
            + ", ".join(c for c in COLUMNS if c not in REQUIRED_COLUMNS)
            + (f" ({'; '.join(details)})" if details else ""),
            FileProblem.BAD_HEADER,
            1,
        )
    ignored = [name for name, key in zip(names, keys, strict=True) if key not in COLUMNS]
    for name in ignored:
        plain = _plain(name)
        # A name that begins with a known one ("initial_value (m3)") while that column itself is
        # missing: ignoring it would lose the column's data for good. Short names such as unit
        # are left out, and next to the real column ("floor plan" beside floor) it is only an
        # extra column.
        like = next(
            (
                c
                for c in COLUMNS
                if len(_plain(c)) >= 5 and plain.startswith(_plain(c)) and c not in keys
            ),
            None,
        )
        if like is not None:
            raise TemplateError(
                f"row 1: the column '{shown(name)}' looks like {like}: name it {like}, or give "
                f"it a name that does not begin with {like}",
                FileProblem.COLUMN_LIKE_KNOWN,
                1,
            )
    if ignored and delimiter == ",":
        listed = [
            f"'{shown(name)}'" if name else f"the empty column {names.index(name) + 1}"
            for name in ignored[:MAX_SHOWN]
        ]
        more = f" and {len(ignored) - MAX_SHOWN} more" if len(ignored) > MAX_SHOWN else ""
        raise TemplateError(
            "row 1: a file separated by ',' may only have the template's columns (a decimal "
            "comma could move a number into another column): delete "
            + ", ".join(listed)
            + more
            + " or save the file with ';'",
            FileProblem.EXTRA_COLUMNS,
            1,
        )
    rows: list[RowInput] = []
    # Rows are counted like the spreadsheet does: one per record, so a line break inside a
    # quoted cell (Alt+Enter) does not shift the numbers of the rows after it.
    row_number = 1
    try:
        for cells in reader:
            row_number += 1
            if len(names) < len(cells) <= width and not any(c.strip() for c in cells[len(names) :]):
                cells = cells[: len(names)]
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) < len(names) and all(key not in COLUMNS for key in keys[len(cells) :]):
                cells = cells + [""] * (len(names) - len(cells))  # an ignored last column left out
            if len(cells) != len(names):
                raise TemplateError(
                    f"row {row_number}: {len(cells)} cells instead of {len(names)}"
                    + (" (a decimal comma needs ';' as the separator)" if delimiter == "," else ""),
                    FileProblem.CELL_COUNT,
                    row_number,
                )
            known = {key: cell for key, cell in zip(keys, cells, strict=True) if key in COLUMNS}
            rows.append(RowInput(ref=row_number, cells=known))
            if len(rows) > MAX_ROWS:
                raise TemplateError(f"more than {MAX_ROWS} rows", FileProblem.TOO_MANY_ROWS)
    except csv.Error as error:
        raise TemplateError(
            f"row {row_number + 1}: {error}", FileProblem.UNREADABLE, row_number + 1
        ) from None
    return TemplateRead(rows=rows, ignored_columns=[name for name in ignored if name])
