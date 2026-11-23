"""Shared helpers for the Twilio setup and maintenance scripts.

Every script authenticates with TWILIO_API_KEY / TWILIO_API_SECRET, like Agent Connect.
"""

import os
import time
from typing import Any

import httpx
from twilio.rest import Client

POLL_ATTEMPTS = 60
POLL_INTERVAL_SECONDS = 3
MEMORY_BASE_URL = "https://memory.twilio.com/v1"
INTELLIGENCE_BASE_URL = "https://intelligence.twilio.com/v3"


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Set {name} in .env first")
    return value


def public_domain() -> str:
    """TWILIO_VOICE_PUBLIC_DOMAIN without scheme or trailing slash."""
    domain = required_env("TWILIO_VOICE_PUBLIC_DOMAIN").strip().rstrip("/")
    for scheme in ("https://", "http://", "wss://", "ws://"):
        if domain.lower().startswith(scheme):
            return domain[len(scheme) :]
    return domain


def api_auth() -> tuple[str, str]:
    return required_env("TWILIO_API_KEY"), required_env("TWILIO_API_SECRET")


def twilio_client() -> Client:
    key, secret = api_auth()
    return Client(key, secret, required_env("TWILIO_ACCOUNT_SID"))


def wait_for(status_url: str, label: str) -> dict[str, Any]:
    """Poll an asynchronous Twilio operation until it completes, and return its result."""
    with httpx.Client(auth=api_auth(), timeout=10) as client:
        for _ in range(POLL_ATTEMPTS):
            operation = client.get(status_url, headers={"Accept": "application/json"})
            operation.raise_for_status()
            body = operation.json()
            status = str(body.get("status", "")).upper()
            if status == "COMPLETED":
                return body.get("resource") or body.get("result") or body
            if status == "FAILED":
                raise RuntimeError(f"{label} failed: {body}")
            time.sleep(POLL_INTERVAL_SECONDS)
    raise RuntimeError(f"{label} timed out after {POLL_ATTEMPTS} status checks")


def resource_id(result: dict[str, Any], label: str) -> str:
    """Read the new resource's ID from the shapes Twilio async operations return."""
    related = result.get("related") or {}
    found = result.get("id") or result.get("configurationId") or related.get("configurationId")
    if not found:
        raise RuntimeError(f"{label} completed but returned no resource ID: {result}")
    return str(found)


class MemoryApi:
    """The few Conversation Memory endpoints the scripts need."""

    def __init__(self, store_id: str) -> None:
        self.store_id = store_id
        self._client = httpx.Client(base_url=MEMORY_BASE_URL, auth=api_auth(), timeout=15)

    @classmethod
    def from_env(cls) -> "MemoryApi":
        return cls(required_env("TWILIO_MEMORY_STORE_ID"))

    def _request(self, method: str, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = self._client.request(method, f"/Stores/{self.store_id}{path}", json=payload)
        response.raise_for_status()
        return response.json()

    def lookup_profile(self, phone: str) -> str | None:
        result = self._request("POST", "/Profiles/Lookup", {"idType": "phone", "value": phone})
        profiles = result.get("profiles", [])
        if not profiles:
            return None
        profile = profiles[0]
        return profile if isinstance(profile, str) else profile.get("id")

    def create_profile(self, phone: str) -> str:
        profile = self._request("POST", "/Profiles", {"traits": {"Contact": {"phone": phone}}})
        return str(profile["id"])

    def add_observations(self, profile_id: str, observations: list[dict[str, Any]]) -> None:
        self._request(
            "POST", f"/Profiles/{profile_id}/Observations", {"observations": observations}
        )

    def recall(
        self,
        profile_id: str,
        query: str | None = None,
        *,
        conversation_id: str | None = None,
        observations_limit: int = 10,
        summaries_limit: int = 5,
    ) -> dict[str, Any]:
        """Recall by conversation context, by query, or (with neither) most recent first."""
        payload: dict[str, Any] = {
            "observationsLimit": observations_limit,
            "summariesLimit": summaries_limit,
        }
        if conversation_id:
            payload["conversationId"] = conversation_id
        elif query:
            payload["query"] = query
        return self._request("POST", f"/Profiles/{profile_id}/Recall", payload)


class IntelligenceApi:
    """The Conversation Intelligence v3 endpoints the scripts need (JSON only)."""

    def __init__(self) -> None:
        self._client = httpx.Client(base_url=INTELLIGENCE_BASE_URL, auth=api_auth(), timeout=15)

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None, **kwargs: Any
    ) -> httpx.Response:
        response = self._client.request(method, path, json=payload, **kwargs)
        if response.is_error:
            raise RuntimeError(f"{method} {path} failed ({response.status_code}): {response.text}")
        return response

    def create_operator(self, payload: dict[str, Any]) -> str:
        return str(self._request("POST", "/ControlPlane/Operators", payload).json()["id"])

    def update_operator(self, operator_id: str, payload: dict[str, Any]) -> None:
        """Replace the operator's prompt and schema; the ETag guards against concurrent edits."""
        path = f"/ControlPlane/Operators/{operator_id}"
        current = self._request("GET", path)
        etag = current.headers.get("ETag")
        self._request("PUT", path, payload, headers={"If-Match": etag} if etag else None)

    def fetch_configuration(self, configuration_id: str) -> dict[str, Any]:
        return self._request("GET", f"/ControlPlane/Configurations/{configuration_id}").json()

    def create_configuration(self, payload: dict[str, Any]) -> str:
        return str(self._request("POST", "/ControlPlane/Configurations", payload).json()["id"])

    def delete_configuration(self, configuration_id: str) -> None:
        self._request("DELETE", f"/ControlPlane/Configurations/{configuration_id}")

    def delete_operator(self, operator_id: str) -> None:
        self._request("DELETE", f"/ControlPlane/Operators/{operator_id}")
