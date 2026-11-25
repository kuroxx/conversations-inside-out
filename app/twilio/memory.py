"""Conversation Memory: summaries, observations, Recall and the person's first name."""

import httpx
from tac.context.memory import MemoryClient
from tac.models.memory import ProfileResponse

from app.balls.models import MemorySnapshot, clean_name


def first_name(profile: ProfileResponse | None) -> str | None:
    contact = (profile.traits if profile else {}).get("Contact") or {}
    return clean_name(contact.get("firstName"))


class TwilioMemory:
    def __init__(self, client: MemoryClient, *, api_key: str, api_secret: str) -> None:
        self._client = client
        self._auth = (api_key, api_secret)

    @property
    def store_id(self) -> str:
        return self._client.store_id

    async def first_name(self, profile_id: str) -> str | None:
        return first_name(await self._client.get_profile(profile_id, trait_groups=["Contact"]))

    async def save_first_name(self, profile_id: str, name: str) -> None:
        """MemoryClient has no profile update."""
        url = f"{self._client.base_url}/v1/Stores/{self._client.store_id}/Profiles/{profile_id}"
        async with httpx.AsyncClient(auth=self._auth, timeout=10) as client:
            response = await client.patch(url, json={"traits": {"Contact": {"firstName": name}}})
            response.raise_for_status()

    async def recall(self, profile_id: str, query: str | None, limit: int) -> list[str]:
        """Top observations across all their conversations: ranked by the query, else newest."""
        recall = await self._client.retrieve_memory(
            profile_id=profile_id,
            query=query,
            observations_limit=limit,
            summaries_limit=0,
            communications_limit=0,
        )
        return [o.content for o in recall.observations[:limit]]

    async def fetch(self, profile_id: str | None, conversation_id: str) -> MemorySnapshot:
        if not profile_id:
            return MemorySnapshot()
        recall = await self._client.retrieve_memory(
            profile_id=profile_id,
            conversation_id=conversation_id,
            observations_limit=20,
            summaries_limit=5,
            communications_limit=0,
        )
        summaries = sorted(
            (s for s in recall.summaries if s.conversation_id == conversation_id),
            key=lambda s: s.created_at,
        )
        observations = [
            o.content for o in recall.observations if conversation_id in (o.conversation_ids or [])
        ]
        return MemorySnapshot(
            summary=summaries[-1].content if summaries else None,
            memories=observations,
        )
