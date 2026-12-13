"""
SubQ adapter: SubQ Savant through its OpenAI-compatible Chat Completions API.

See https://docs.subq.ai/endpoints/chat-completions-api/.

The API is OpenAI's shape, so the OpenAI SDK is used with its base URL pointed here. Savant
always reasons before it answers, and the reasoning cannot be turned off: the least effort
is `low`. Its reasoning arrives apart from the answer (`delta.reasoning`), which the SDK
does not declare, and is never read as part of the reply.
"""

from collections.abc import Iterable
from types import MappingProxyType
from typing import Literal, cast

from openai import AsyncOpenAI, AsyncStream, Omit, omit
from openai.types.chat import (
    ChatCompletionChunk,
    ChatCompletionMessageFunctionToolCallParam,
    ChatCompletionMessageParam,
    ChatCompletionToolChoiceOptionParam,
    ChatCompletionToolParam,
)
from openai.types.shared_params import ReasoningEffort, ResponseFormatJSONSchema

from app.config import settings

__all__ = [
    "ChatCompletionMessageFunctionToolCallParam",
    "ChatCompletionMessageParam",
    "ChatCompletionToolChoiceOptionParam",
    "ChatCompletionToolParam",
    "ResponseFormatJSONSchema",
    "SubQAdapterClass",
]

_BASE_URL = "https://api.subq.ai/v1"


class _Types:
    type AvailableModels = Literal["Savant 1.4"]
    model_map = MappingProxyType[AvailableModels, str](
        {
            "Savant 1.4": "subq-savant-1.4",
        }
    )


class SubQAdapterClass:
    """SubQ's Chat Completions API. Every request is stateless: the caller sends the history.

    Two things differ from the OpenAI adapter and are easy to trip over:

    - Reasoning cannot be turned off: `reasoning_effort` is `low`, `high` or `max`, and
      `none` is refused. The reasoning is billed as output and shares `max_tokens` with
      the answer, so a low cap can be spent before any answer is written.
    - There is no built-in web search on this endpoint, and no deferred loading of tools:
      every tool is declared up front.
    """

    class Tools:
        """Tool builders for the Chat Completions API."""

        @staticmethod
        def function(
            *,
            name: str,
            description: str,
            parameters: dict[str, object],
            strict: bool = True,
        ) -> ChatCompletionToolParam:
            """Build a function tool the caller runs itself, strict unless told otherwise.

            The model's call arrives as `tool_calls` on the assistant message; send the
            result back as a `tool` message with the same id. A strict tool's `parameters`
            must keep to the subset the API allows. A schema written elsewhere, such as a
            tool server's, may not: sent with `strict` off, the arguments are the model's
            best effort.
            """
            tool: ChatCompletionToolParam = {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": parameters,
                },
            }
            if strict:
                tool["function"]["strict"] = True
            return tool

    def __init__(self) -> None:
        self._client: AsyncOpenAI | None = None

    async def initialize(self) -> None:
        if not settings.subq_api_key:
            return
        self._client = AsyncOpenAI(api_key=settings.subq_api_key, base_url=_BASE_URL)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    async def stream_completion(
        self,
        *,
        model: _Types.AvailableModels,
        messages: Iterable[ChatCompletionMessageParam],
        tools: Iterable[ChatCompletionToolParam] | Omit = omit,
        tool_choice: ChatCompletionToolChoiceOptionParam | Omit = omit,
        reasoning_effort: Literal["low", "high", "max"] | Omit = omit,
        max_tokens: int | Omit = omit,
        response_format: ResponseFormatJSONSchema | Omit = omit,
        prompt_cache_key: str | None = None,
    ) -> AsyncStream[ChatCompletionChunk]:
        """Create a streamed Chat Completions request and return its raw SDK chunks.

        Usage is asked for on the stream's last chunk (`stream_options`). To stop the
        request early, close what is returned (`contextlib.aclosing`): that closes the
        connection there and then.

        `prompt_cache_key` is the session the prompt cache is kept for, such as the gem's
        id: the same key on every turn makes the shared prefix more likely to be served
        from the cache. Nothing about the answer changes with it.
        """
        return await self.client.chat.completions.create(
            model=_Types.model_map[model],
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
            # SubQ rejects an empty tools array, including on a worker with no tools.
            tools=tools or omit,
            tool_choice=tool_choice if tools else omit,
            # `max` is SubQ's own top effort, which the SDK's type does not know.
            reasoning_effort=cast("ReasoningEffort", reasoning_effort),
            max_tokens=max_tokens,
            response_format=response_format,
            prompt_cache_key=prompt_cache_key or omit,
        )

    @property
    def configured(self) -> bool:
        """Whether an API key was provided."""
        return self._client is not None

    @property
    def client(self) -> AsyncOpenAI:
        if self._client is None:
            raise RuntimeError("SubQ client not initialized or API key not configured")
        return self._client
