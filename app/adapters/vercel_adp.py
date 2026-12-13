"""
Vercel adapter: models through Vercel's AI Gateway, over its OpenAI-compatible Chat
Completions API.

See https://vercel.com/docs/ai-gateway/sdks-and-apis/openai-chat-completions.

The API is OpenAI's shape, so the OpenAI SDK is used with its base URL pointed here. The
gateway serves many makers' models under one key, each named `creator/model`: the models
a gem can use are the ones Cortex lists, mapped to those ids here. Reasoning arrives apart
from the answer (`delta.reasoning`), as it does from SubQ, and is never read as part of
the reply. How much a model thinks is asked for with OpenAI's `reasoning_effort`, which the
gateway maps to each maker's own setting.
"""

from collections.abc import Iterable
from types import MappingProxyType
from typing import Literal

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
    "ReasoningEffort",
    "ResponseFormatJSONSchema",
    "VercelAdapterClass",
]

_BASE_URL = "https://ai-gateway.vercel.sh/v1"


class _Types:
    type AvailableModels = Literal[
        "Gemini 3.6 Flash", "Kimi K2.5", "DeepSeek V4 Pro", "Savant 1.4 (Vercel)"
    ]
    model_map = MappingProxyType[AvailableModels, str](
        {
            "Gemini 3.6 Flash": "google/gemini-3.6-flash",
            "Kimi K2.5": "moonshotai/kimi-k2.5",
            "DeepSeek V4 Pro": "deepseek/deepseek-v4-pro",
            "Savant 1.4 (Vercel)": "subquadratic/subq-savant-1.4",
        }
    )


class VercelAdapterClass:
    """Vercel AI Gateway's Chat Completions API. Every request is stateless: the caller
    sends the history.

    Two things are worth knowing:

    - The model id is the gateway's (`creator/model`), not the name a gem knows it by.
    - It is a gateway: the same request is served by whichever maker's model is named,
      and the gateway maps reasoning effort, caching and tools to that maker. The OpenAI
      SDK's shape is all it promises, so nothing here may rely on one maker's own fields.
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
        if not settings.vercel_gateway_api_key:
            return
        self._client = AsyncOpenAI(
            api_key=settings.vercel_gateway_api_key, base_url=_BASE_URL
        )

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
        reasoning_effort: ReasoningEffort | Omit = omit,
        max_tokens: int | Omit = omit,
        response_format: ResponseFormatJSONSchema | Omit = omit,
    ) -> AsyncStream[ChatCompletionChunk]:
        """Create a streamed Chat Completions request and return its raw SDK chunks.

        Usage is asked for on the stream's last chunk (`stream_options`). To stop the
        request early, close what is returned (`contextlib.aclosing`): that closes the
        connection there and then.

        `reasoning_effort` is OpenAI's field, which the gateway maps to the named model's
        own reasoning setting; left out, the model's default applies. Nothing about the
        answer is kept by the gateway between requests.
        """
        return await self.client.chat.completions.create(
            model=_Types.model_map[model],
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
            tools=tools or omit,
            tool_choice=tool_choice if tools else omit,
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
            response_format=response_format,
        )

    @property
    def configured(self) -> bool:
        """Whether an API key was provided."""
        return self._client is not None

    @property
    def client(self) -> AsyncOpenAI:
        if self._client is None:
            raise RuntimeError("Vercel client not initialized or API key not configured")
        return self._client
