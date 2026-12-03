"""The import's check against the register (owner, 2026-11-21): warnings, never refusals.

docs/API.md section 1, `import-building`. A spreadsheet can lose an apartment (its rows deleted)
or change an area (45,36 read as 4536); the register's draft of the same building shows both.
Numbers and areas of a building are no personal data.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from src.app.filling.draft import DraftApartmentRow
from src.app.filling.layout import BuildingLayout, round_area, same_number
from src.modules.property.schemas import ObjectKind

MAX_NUMBERS = 10
MAX_AREA_LINES = 20
AREA_TOLERANCE_M2 = Decimal("1")
AREA_TOLERANCE_SHARE = Decimal("0.02")


class RegisterWarningCode(StrEnum):
    REGISTER_HAS_MORE = "REGISTER_HAS_MORE"  # the register lists apartments the rows lack
    NOT_IN_REGISTER = "NOT_IN_REGISTER"  # the rows have apartments the register does not list
    AREA_DIFFERS = "AREA_DIFFERS"  # one apartment, by more than 1 m2 and 2 %


@dataclass(frozen=True)
class RegisterWarning:
    code: RegisterWarningCode
    numbers: list[str] = field(default_factory=list)
    area_m2: Decimal | None = None
    register_area_m2: Decimal | None = None


def _numbers(numbers: list[str]) -> str:
    shown = ", ".join(numbers[:MAX_NUMBERS])
    more = len(numbers) - MAX_NUMBERS
    return shown + (f" and {more} more" if more > 0 else "")


def register_differences(
    layout: BuildingLayout, register: list[DraftApartmentRow]
) -> list[RegisterWarning]:
    """Apartments the layout or the register lacks, and areas that differ by more than 1 m2 and
    2 % (both, so rounding and small measuring differences never warn); every one of them."""
    # The register lists apartments; parking spaces and garages are compared later (epic E12 X3).
    in_file = {
        same_number(a.number): a for a in layout.apartments if a.kind == ObjectKind.APARTMENT
    }
    in_register = {same_number(a.number): a for a in register}
    warnings: list[RegisterWarning] = []
    lacking = [a.number for key, a in in_register.items() if key not in in_file]
    if lacking:
        warnings.append(RegisterWarning(RegisterWarningCode.REGISTER_HAS_MORE, lacking))
    extra = [a.number for key, a in in_file.items() if key not in in_register]
    if extra:
        warnings.append(RegisterWarning(RegisterWarningCode.NOT_IN_REGISTER, extra))
    for key, apartment in in_file.items():
        listed = in_register.get(key)
        if listed is None or listed.area_m2 is None or apartment.area_m2 is None:
            continue
        register_area = round_area(listed.area_m2)
        difference = abs(apartment.area_m2 - register_area)
        if difference > AREA_TOLERANCE_M2 and difference > register_area * AREA_TOLERANCE_SHARE:
            warnings.append(
                RegisterWarning(
                    RegisterWarningCode.AREA_DIFFERS,
                    [apartment.number],
                    area_m2=apartment.area_m2,
                    register_area_m2=register_area,
                )
            )
    return warnings


def register_warnings(layout: BuildingLayout, register: list[DraftApartmentRow]) -> list[str]:
    """The differences as the import command prints them: at most 10 numbers per line and 20
    area lines."""
    lines: list[str] = []
    areas = 0
    for warning in register_differences(layout, register):
        if warning.code == RegisterWarningCode.REGISTER_HAS_MORE:
            lines.append(
                "warning: the register lists apartments the file does not have: "
                + _numbers(warning.numbers)
            )
        elif warning.code == RegisterWarningCode.NOT_IN_REGISTER:
            lines.append(
                "warning: the file has apartments the register does not list: "
                + _numbers(warning.numbers)
            )
        else:
            areas += 1
            if areas <= MAX_AREA_LINES:
                lines.append(
                    f"warning: apartment {warning.numbers[0]}: area {warning.area_m2} m2, "
                    f"the register says {warning.register_area_m2} m2"
                )
    if areas > MAX_AREA_LINES:
        lines.append(f"warning: and {areas - MAX_AREA_LINES} more areas differ")
    return lines
