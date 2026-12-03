"""The building's register block for the filling: its apartment draft, read from what is stored.

Shared by the operator commands and the setup wizard (docs/API.md section 1). Never a call to the
register: the block was fetched before (find-building and the installer, or the register card in
the app, which count against the daily quota); only the command's `--from-register <code>` fetches
a building again, in the command itself.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.filling.draft import DraftApartmentRow, LeftOut, from_register
from src.modules.property.registry import BuildingRegistryService
from src.plugins.registry import BuildingRegistryProvider, PluginRegistry, RegistryFacts


@dataclass(frozen=True)
class RegisterSource:
    """The register of the building's country (None: no provider enabled) and the building's
    stored block (accepted, else the proposal; None: none yet)."""

    registry: BuildingRegistryService
    provider: BuildingRegistryProvider | None
    block: RegistryFacts | None


async def register_source(
    session: AsyncSession, plugins: PluginRegistry, building_id: uuid.UUID, country_code: str
) -> RegisterSource:
    registry = BuildingRegistryService(session, plugins)
    provider = registry.provider_for(country_code)
    block = await registry.stored_block(building_id) if provider is not None else None
    return RegisterSource(registry, provider, block)


def apartment_draft(
    provider: BuildingRegistryProvider, block: RegistryFacts
) -> tuple[list[DraftApartmentRow], list[LeftOut]]:
    return from_register(provider.apartment_draft(block))


async def register_apartments(
    session: AsyncSession, plugins: PluginRegistry, building_id: uuid.UUID, country_code: str
) -> list[DraftApartmentRow] | None:
    """The register's apartments of the building, for the check against the rows; None without
    an enabled provider or a stored block."""
    source = await register_source(session, plugins, building_id, country_code)
    if source.provider is None or source.block is None:
        return None
    apartments, _ = apartment_draft(source.provider, source.block)
    return apartments
