"""
Cartesia adapter responsible for streaming text-to-speech over the contexts WebSocket API.

Responsibilities:
- Open one TTS WebSocket per conversation
- Run one context per utterance: text fragments in, raw PCM audio and word timings
  out, cancellable

See https://docs.cartesia.ai/use-the-api/tts-websocket/contexts for the wire protocol.
"""

from collections.abc import AsyncIterator
from types import MappingProxyType
from typing import Literal, NamedTuple

from cartesia.resources.tts import AsyncTTSResourceConnection, AsyncWebSocketContext

from app.adapters.cartesia_stt_adp import CartesiaAdapterBase

__all__ = [
    "CartesiaTTSAdapterClass",
    "CartesiaTTSContext",
    "CartesiaTTSSession",
    "CartesiaTTSVoice",
    "CartesiaTTSWord",
]

# Seconds without any event from Cartesia before a context gives up.
_CONTEXT_TIMEOUT = 30.0

type CartesiaTTSVoice = Literal["female", "male"]


class CartesiaTTSWord(NamedTuple):
    """One word of an utterance, as Cartesia timed it."""

    text: str
    start: float  # seconds from the start of the utterance's audio
    end: float  # the same, for where the word ends


class _Types:
    """Group private Cartesia TTS model, voice and audio settings."""

    type AvailableModels = Literal["Sonic 3.6"]
    model_map = MappingProxyType[AvailableModels, str]({"Sonic 3.6": "sonic-3.6"})
    voice_map = MappingProxyType[CartesiaTTSVoice, str](
        {
            "female": "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4",
            "male": "630ed21c-2c5c-41cf-9d82-10a7fd668370",
        }
    )
    # Raw 16-bit mono PCM: no container, so chunks can be played as they arrive.
    sample_rate = 24000
    output_format = MappingProxyType(
        {"container": "raw", "encoding": "pcm_s16le", "sample_rate": sample_rate}
    )


class CartesiaTTSContext:
    """One utterance: push text fragments in order, iterate audio and word timings out."""

    def __init__(self, context: AsyncWebSocketContext) -> None:
        self._context = context

    async def push(self, text: str) -> None:
        """Add the next fragment of text. Cartesia joins fragments into one utterance."""
        await self._context.push(text)

    async def finish(self) -> None:
        """Say that no more text is coming; the remaining audio still arrives."""
        await self._context.no_more_inputs()

    async def events(self) -> AsyncIterator[bytes | list[CartesiaTTSWord]]:
        """Yield PCM chunks and word timings, as they arrive, until the utterance is done.

        The words are the whitespace-separated words of the pushed text, in order. Each
        timing arrives about when the audio for that word does.
        """
        async for event in self._context.receive():
            if event.type == "chunk":
                if event.audio:
                    yield event.audio
            elif event.type == "timestamps":
                if timings := event.word_timestamps:
                    yield [
                        CartesiaTTSWord(text, start, end)
                        for text, start, end in zip(
                            timings.words, timings.start, timings.end, strict=True
                        )
                    ]
            elif event.type == "error":
                raise RuntimeError(f"Cartesia speech synthesis failed: {event.error}")

    async def cancel(self) -> None:
        """Stop generating this utterance now."""
        await self._context.cancel()


class CartesiaTTSSession:
    """One TTS WebSocket, owned by one conversation."""

    def __init__(self, connection: AsyncTTSResourceConnection, *, model: str, voice: str) -> None:
        self._connection = connection
        self._model = model
        self._voice = voice

    def context(self) -> CartesiaTTSContext:
        """Start a new utterance on this connection."""
        return CartesiaTTSContext(
            self._connection.context(
                model_id=self._model,
                voice={"mode": "id", "id": self._voice},
                output_format=_Types.output_format,
                add_timestamps=True,
                timeout=_CONTEXT_TIMEOUT,
            )
        )

    async def close(self) -> None:
        """Close the underlying WebSocket."""
        await self._connection.close()


class CartesiaTTSAdapterClass(CartesiaAdapterBase):
    """Streaming speech synthesis."""

    sample_rate = _Types.sample_rate

    async def connect(
        self,
        *,
        model: _Types.AvailableModels = "Sonic 3.6",
        voice: CartesiaTTSVoice = "female",
    ) -> CartesiaTTSSession:
        """Open a TTS WebSocket. The caller owns the session and must `close()` it."""
        connection = await self.client.tts.websocket_connect().enter()
        return CartesiaTTSSession(
            connection,
            model=_Types.model_map[model],
            voice=_Types.voice_map[voice],
        )
