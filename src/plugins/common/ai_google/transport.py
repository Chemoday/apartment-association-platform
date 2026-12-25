"""How plugin common.ai_google reaches Gemini: the Gemini API with a key, Vertex AI with an API
key (Vertex AI express mode, a key bound to a service account), or Vertex AI with a service
account's own key.

All three take the same `generateContent` body. A key goes in the `x-goog-api-key` header, never
in the URL; with a service account, Vertex AI gets a short-lived OAuth token, signed here with
its key (pyjwt and cryptography, already dependencies of the project). Every request goes through
src/plugins/outbound.py; failures become AiProviderError with a machine code only.
"""

import asyncio
import base64
import binascii
import json
import re
import time
from collections.abc import Mapping
from typing import Any, Protocol

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from src.plugins.outbound import OutboundError, post_json
from src.plugins.registry import AiProviderError

GEMINI_API_HOST = "generativelanguage.googleapis.com"
TOKEN_HOST = "oauth2.googleapis.com"
TOKEN_URL = f"https://{TOKEN_HOST}/token"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
TOKEN_LIFETIME_SECONDS = 3600
TOKEN_RENEW_BEFORE_SECONDS = 300
_LOCATION = re.compile(r"global|[a-z]+-[a-z]+\d{1,2}")
_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")


class Transport(Protocol):
    async def generate(
        self, model: str, body: Mapping[str, Any], deadline_seconds: float
    ) -> dict[str, Any]:
        """POST `body` to the model's generateContent and return the JSON answer."""
        ...


class _NotAuthorized(AiProviderError):
    """The provider refused the credential (401)."""


async def _post(
    url: str,
    hosts: frozenset[str],
    deadline_seconds: float,
    http: httpx.AsyncBaseTransport | None,
    **request: Any,
) -> dict[str, Any]:
    try:
        status, answer = await post_json(
            url, hosts, deadline_seconds=deadline_seconds, transport=http, **request
        )
    except OutboundError as failure:
        raise AiProviderError(
            "UNREACHABLE" if failure.reason == "UNREACHABLE" else "BAD_STATUS"
        ) from None
    if status == 401:
        raise _NotAuthorized("BAD_STATUS")
    if status != 200 or not isinstance(answer, dict):
        raise AiProviderError("BAD_STATUS")
    return answer


class GeminiApi:
    """The Gemini API (Google AI Studio) with an API key."""

    def __init__(self, api_key: str, http: httpx.AsyncBaseTransport | None = None) -> None:
        self._key = api_key
        self._http = http

    def __repr__(self) -> str:  # never the key
        return "GeminiApi()"

    async def generate(
        self, model: str, body: Mapping[str, Any], deadline_seconds: float
    ) -> dict[str, Any]:
        url = f"https://{GEMINI_API_HOST}/v1beta/models/{model}:generateContent"
        return await _post(
            url,
            frozenset({GEMINI_API_HOST}),
            deadline_seconds,
            self._http,
            json_body=body,
            headers={"x-goog-api-key": self._key},
        )


def _vertex_host(location: str) -> str:
    """The endpoint of a Vertex AI location; `global` has no regional host."""
    return (
        "aiplatform.googleapis.com"
        if location == "global"
        else f"{location}-aiplatform.googleapis.com"
    )


def _vertex_place(project: str, location: str) -> tuple[str, str]:
    if not _PROJECT.fullmatch(project):
        raise RuntimeError("AI_GOOGLE_VERTEX_PROJECT is not a Google Cloud project id")
    if not _LOCATION.fullmatch(location):
        raise RuntimeError(
            "AI_GOOGLE_VERTEX_LOCATION is not a region such as europe-west4, or global"
        )
    host = _vertex_host(location)
    return (
        host,
        f"https://{host}/v1/projects/{project}/locations/{location}/publishers/google/models",
    )


class VertexApiKey:
    """Vertex AI with an API key bound to a service account (Vertex AI express mode)."""

    def __init__(
        self,
        project: str,
        location: str,
        api_key: str,
        http: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._host, self._models = _vertex_place(project, location)
        self._location = location
        self._key = api_key
        self._http = http

    def __repr__(self) -> str:  # never the key
        return f"VertexApiKey(location={self._location!r})"

    async def generate(
        self, model: str, body: Mapping[str, Any], deadline_seconds: float
    ) -> dict[str, Any]:
        return await _post(
            f"{self._models}/{model}:generateContent",
            frozenset({self._host}),
            deadline_seconds,
            self._http,
            json_body=body,
            headers={"x-goog-api-key": self._key},
        )


class ServiceAccount:
    """The parts of a service account's JSON key that the token request needs."""

    def __init__(self, email: str, private_key: RSAPrivateKey) -> None:
        self.email = email
        self.private_key = private_key

    def __repr__(self) -> str:  # never the key
        return "ServiceAccount()"

    @classmethod
    def from_base64(cls, encoded: str) -> "ServiceAccount":
        """Read AI_GOOGLE_VERTEX_CREDENTIALS_B64; the error never shows the content."""
        try:
            info = json.loads(base64.b64decode(encoded, validate=True))
            if info.get("type") != "service_account":
                raise ValueError
            email = info["client_email"]
            key = load_pem_private_key(info["private_key"].encode(), password=None)
        except (binascii.Error, ValueError, KeyError, TypeError, AttributeError):
            raise RuntimeError(
                "AI_GOOGLE_VERTEX_CREDENTIALS_B64 is not a base64 service account JSON key"
            ) from None
        if not isinstance(key, RSAPrivateKey) or not isinstance(email, str):
            raise RuntimeError("AI_GOOGLE_VERTEX_CREDENTIALS_B64 holds no RSA service account key")
        return cls(email, key)


class VertexAi:
    """Vertex AI in one region, with a token of the service account, renewed before it ends."""

    def __init__(
        self,
        project: str,
        location: str,
        account: ServiceAccount,
        http: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._host, self._models = _vertex_place(project, location)
        self._location = location
        self._account = account
        self._http = http
        self._token = ""
        self._token_until = 0.0
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:
        return f"VertexAi(location={self._location!r})"

    async def generate(
        self, model: str, body: Mapping[str, Any], deadline_seconds: float
    ) -> dict[str, Any]:
        token = await self._access_token(deadline_seconds)
        try:
            return await _post(
                f"{self._models}/{model}:generateContent",
                frozenset({self._host}),
                deadline_seconds,
                self._http,
                json_body=body,
                headers={"Authorization": f"Bearer {token}"},
            )
        except _NotAuthorized:
            if self._token == token:  # revoked before its time: the next call asks for a new one
                self._token_until = 0.0
            raise

    async def _access_token(self, deadline_seconds: float) -> str:
        async with self._lock:
            if time.time() < self._token_until - TOKEN_RENEW_BEFORE_SECONDS:
                return self._token
            now = int(time.time())
            assertion = jwt.encode(
                {
                    "iss": self._account.email,
                    "scope": SCOPE,
                    "aud": TOKEN_URL,
                    "iat": now,
                    "exp": now + TOKEN_LIFETIME_SECONDS,
                },
                self._account.private_key,
                algorithm="RS256",
            )
            answer = await _post(
                TOKEN_URL,
                frozenset({TOKEN_HOST}),
                deadline_seconds,
                self._http,
                form={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
            token, lifetime = answer.get("access_token"), answer.get("expires_in")
            if not isinstance(token, str) or not isinstance(lifetime, int):
                raise AiProviderError("BAD_ANSWER")
            self._token, self._token_until = token, now + lifetime
            return token
