"""AI provider plugin "common.ai_google": Gemini through the Gemini API or Vertex AI (epic E15).

docs/DEPLOYMENT.md "AI providers". Exactly one way must be configured: AI_GOOGLE_API_KEY alone
(the Gemini API of Google AI Studio); AI_GOOGLE_API_KEY with AI_GOOGLE_VERTEX_PROJECT and
AI_GOOGLE_VERTEX_LOCATION (Vertex AI with an API key, express mode); or the project, the
location and AI_GOOGLE_VERTEX_CREDENTIALS_B64 (Vertex AI with a service account). Otherwise the
app does not start. Capabilities: TRANSLATION.
"""

from src.plugins.common.ai_google.translation import GoogleTranslation
from src.plugins.common.ai_google.transport import (
    GeminiApi,
    ServiceAccount,
    Transport,
    VertexAi,
    VertexApiKey,
)
from src.plugins.registry import AiProvider, PluginRegistry

PROVIDER_NAME = "google"


def build_transport(registry: PluginRegistry) -> Transport:
    """One of three ways, by the settings that are set (docs/DEPLOYMENT.md "AI providers"):
    a key alone is the Gemini API; a key with a Vertex project and location is Vertex AI with an
    API key (express mode); a Vertex project, location and service account key is Vertex AI with
    a service account. Anything else stops the start."""
    settings = registry.settings
    key = settings.AI_GOOGLE_API_KEY.get_secret_value()
    project = settings.AI_GOOGLE_VERTEX_PROJECT
    location = settings.AI_GOOGLE_VERTEX_LOCATION
    credentials = settings.AI_GOOGLE_VERTEX_CREDENTIALS_B64.get_secret_value()
    if key and credentials:
        raise RuntimeError(
            "plugin common.ai_google needs AI_GOOGLE_API_KEY or AI_GOOGLE_VERTEX_CREDENTIALS_B64, "
            "not both"
        )
    if key and not project and not location:
        return GeminiApi(key)
    vertex = {"AI_GOOGLE_VERTEX_PROJECT": project, "AI_GOOGLE_VERTEX_LOCATION": location}
    if not key:
        vertex["AI_GOOGLE_VERTEX_CREDENTIALS_B64"] = credentials
    missing = sorted(name for name, value in vertex.items() if not value)
    if missing:
        way = (
            "Vertex AI with an API key also needs "
            if key
            else "plugin common.ai_google needs AI_GOOGLE_API_KEY, or "
        )
        raise RuntimeError(way + ", ".join(missing))
    if key:
        return VertexApiKey(project, location, key)
    return VertexAi(project, location, ServiceAccount.from_base64(credentials))


def register(registry: PluginRegistry) -> None:
    settings = registry.settings
    transport = build_transport(registry)
    registry.register_ai_provider(
        AiProvider(
            name=PROVIDER_NAME,
            translation=GoogleTranslation(
                transport, settings.AI_TRANSLATION_MODEL, settings.AI_TIMEOUT_SECONDS
            ),
        )
    )
