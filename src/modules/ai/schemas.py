"""Public DTOs of the AI layer (docs/ARCHITECTURE.md 17)."""

from dataclasses import dataclass
from enum import StrEnum

from src.plugins.registry import Capability


class Unit(StrEnum):
    """What a capability's quota counts."""

    CHARACTERS = "CHARACTERS"


UNITS: dict[Capability, Unit] = {Capability.TRANSLATION: Unit.CHARACTERS}


class QuotaReason(StrEnum):
    """Which quota refused a call (the `reason` of 429 RATE_LIMITED)."""

    USER_HOURLY = "USER_HOURLY"
    USER_DAILY = "USER_DAILY"
    INSTALLATION_MONTHLY = "INSTALLATION_MONTHLY"


@dataclass(frozen=True)
class AiLimits:
    """The quotas of one capability, from the feature module's settings."""

    calls_per_user_hour: int
    units_per_user_day: int
    units_per_month: int | None  # None: no monthly limit of the installation (still counted)
