"""
Cartesia adapter responsible for realtime speech-to-text over the turns WebSocket API.

See https://docs.cartesia.ai/api-reference/stt/turns/websocket for the wire protocol.
"""

from collections.abc import AsyncIterator

from cartesia import AsyncCartesia
from cartesia.resources.stt.auto_finalize import AsyncAutoFinalizeResourceConnection
from cartesia.types.stt import STTAutoFinalizeWebsocketResponse

from app.config import settings

# Cartesia SDK types re-exported (see __all__) so entities can narrow received events
# without importing `cartesia.*` themselves: the adapter stays the SDK boundary.
__all__ = [
    "CartesiaAdapterBase",
    "CartesiaSTTAdapterClass",
    "CartesiaSTTSession",
    "STTAutoFinalizeWebsocketResponse",
]

# The turns API is documented against a newer API version than the one the SDK
# (cartesia==3.3.0) pins by default, so it is overridden here, for speech synthesis too.
# Re-verify on SDK upgrade.
_CARTESIA_VERSION = "2026-03-01"

# Turn detection at Cartesia's documented server defaults, sent when connecting.
_TURN_QUERY: dict[str, object] = {
    "turn_start_threshold": 0.8,
    "turn_eager_end_threshold": 0.4,
    "turn_end_threshold": 0.2,
    "turn_end_timeout_ms": 5600,
}


class CartesiaAdapterBase:
    """The async Cartesia client, for speech-to-text and text-to-speech alike."""

    def __init__(self) -> None:
        self._client: AsyncCartesia | None = None

    async def initialize(self) -> None:
        if not settings.cartesia_api_key:
            return

        # The version header rides on every request including the WebSocket handshake,
        # so it is the single place the API version is pinned.
        self._client = AsyncCartesia(
            api_key=settings.cartesia_api_key,
            default_headers={"cartesia-version": _CARTESIA_VERSION},
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    @property
    def client(self) -> AsyncCartesia:
        if self._client is None:
            raise RuntimeError("Cartesia client not initialized or API key not configured")
        return self._client


class CartesiaSTTSession:
    """Small lifecycle wrapper around Cartesia's typed STT WebSocket connection."""

    def __init__(self, connection: AsyncAutoFinalizeResourceConnection) -> None:
        self._connection = connection

    async def send_audio(self, audio: bytes) -> None:
        """Send one raw audio chunk: 16-bit mono PCM at 16 kHz."""
        await self._connection.send_raw(audio)

    async def events(self) -> AsyncIterator[STTAutoFinalizeWebsocketResponse]:
        """Iterate typed Cartesia STT events until the server closes the socket."""
        async for event in self._connection:
            yield event

    async def close(self) -> None:
        """Close the underlying WebSocket immediately."""
        await self._connection.close()


class CartesiaSTTAdapterClass(CartesiaAdapterBase):
    """Realtime STT sessions with turn detection."""

    async def connect_auto_turns(self) -> CartesiaSTTSession:
        """Open an auto-turn STT session. The caller owns it and must `close()` it."""
        connection = await self.client.stt.auto_finalize.websocket(
            encoding="pcm_s16le",
            model="ink-2",
            sample_rate=16000,
            extra_query=_TURN_QUERY,
        ).enter()
        return CartesiaSTTSession(connection)
