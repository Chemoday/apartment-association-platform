"""The chairman's switch of the translation (docs/API.md sections 9 and 15).

Read with `BuildingSettings(session).get(building_id, SPEC)`; module building_settings collects
`SETTINGS`.
"""

from src.modules.building_settings.service import BoolSetting

# Off by default: texts go to the server's AI provider only once the chairman decides so.
TRANSLATION_ENABLED = BoolSetting("translation.enabled", default=False)

SETTINGS = (TRANSLATION_ENABLED,)
