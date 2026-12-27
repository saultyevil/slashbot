"""Offline tests for Gemini requests and Discord chatbot integration."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
import pytest_asyncio
from google import genai
from google.genai import types

from slashbot.cogs.chatbot.channel import Channel
from slashbot.cogs.chatbot.chat import Chat, Chats
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import (
    LLM,
    ImageInput,
    InputRole,
    LLMGenerationFailureError,
    LLMInput,
    LLMResponse,
    TextInput,
    VideoInput,
)
from slashbot.settings import get_settings

if TYPE_CHECKING:
    from disnake import Message

CLAUDE_MODEL = "claude-haiku-5-5"
GEMINI_MODEL = "gemini-4-hydrogen"
IMAGE_URL = "https://example.org/image.png?signature=test"


@pytest_asyncio.fixture
async def gemini_requests(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[list[tuple[str, dict[str, Any]]]]:
    """Exercise the installed Google SDK without network access."""
    requests = []
    monkeypatch.setattr(get_settings().cogs.chatbot, "enable_web_search", True)

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path.endswith(":countTokens"):
            return httpx.Response(200, json={"totalTokens": 40})
        candidate = {"content": {"role": "model", "parts": [{"text": "The answer."}]}}
        if body.get("tools"):
            candidate["groundingMetadata"] = {"webSearchQueries": ["query"]}
        return httpx.Response(
            200,
            json={
                "candidates": [candidate],
                "usageMetadata": {
                    "promptTokenCount": 40,
                    "candidatesTokenCount": 10,
                    "thoughtsTokenCount": 20,
                    "toolUsePromptTokenCount": 5,
                    "totalTokenCount": 75,
                },
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
    sdk = genai.Client(
        api_key="test-key", vertexai=False, http_options=types.HttpOptions(httpx_async_client=http_client)
    )
    monkeypatch.setattr("slashbot.llm.clients.gemini.genai.Client", lambda **_: sdk)
    async with sdk.aio:
        yield requests


@pytest.mark.asyncio
async def test_chat_accepts_default_model_with_surrounding_whitespace(
    gemini_requests: list[tuple[str, dict[str, Any]]],
) -> None:
    """Use the canonical model ID for a padded default model value."""
    chat = Chats(f" {GEMINI_MODEL} ", "Plain voice.")["1"]

    await chat.llm.generate_response(LLMInput(TextInput("Hello.")))

    assert chat.model == GEMINI_MODEL
    assert gemini_requests[-1][0].endswith(f"/{GEMINI_MODEL}:generateContent")


@pytest.mark.asyncio
async def test_discord_preferred_image_url_is_sent_to_both_clients(
    gemini_requests: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preserve image URLs and their MIME types through Discord and both adapters."""
    monkeypatch.setattr(get_settings().keys, "claude", "test-key")
    monkeypatch.setattr(get_settings().cogs.chatbot, "prefer_image_urls", True)
    download = AsyncMock()
    monkeypatch.setattr(ImageInput, "download_and_encode", download)
    message = SimpleNamespace(attachments=[], embeds=[SimpleNamespace(type="image", url=IMAGE_URL)])
    cog = object.__new__(ChatBot)

    images = await cog._get_images_in_message(cast("Message", message))  # noqa: SLF001
    download.assert_not_awaited()
    prompt = LLMInput(TextInput("Describe the image."), images=images)
    claude_payload = await LLM(CLAUDE_MODEL).assemble_input_payload(prompt)
    assert claude_payload[0]["content"][1]["source"] == {"type": "url", "url": IMAGE_URL}

    await LLM(GEMINI_MODEL).generate_response(prompt)
    parts = gemini_requests[-1][1]["contents"][0]["parts"]
    assert parts[1] == {"fileData": {"mime_type": "image/png", "file_uri": IMAGE_URL}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "thinking_level"),
    [
        ("gemini-4-hydrogen", "LOW"),
        ("gemini-4-neon", "LOW"),
        ("gemini-3.8-flash", "LOW"),
        ("gemini-3.6-flash", "MINIMAL"),
        ("gemini-3.5-flash-lite", "MINIMAL"),
    ],
)
async def test_gemini_limits_videos_and_reports_total_usage(
    gemini_requests: list[tuple[str, dict[str, Any]]],
    model: str,
    thinking_level: str,
) -> None:
    """Route each model with its thinking level and the same capped payload for counting and generation."""
    videos = [VideoInput(f"https://youtu.be/{number:011d}") for number in range(12)]
    turns = [
        LLMInput(TextInput("Old videos."), videos=videos[:4]),
        LLMInput(TextInput("Old response."), role=InputRole.assistant),
        LLMInput(TextInput("New videos."), videos=videos[4:], images=ImageInput(IMAGE_URL)),
    ]
    assert model in Chats.SUPPORTED_MODELS
    llm = LLM(model)
    await llm.count_tokens(turns)
    reply = await llm.generate_response(turns)

    (count_path, count), (generation_path, generation) = gemini_requests
    assert count_path.endswith(f"/{model}:countTokens")
    assert generation_path.endswith(f"/{model}:generateContent")
    assert count["contents"] == generation["contents"]
    assert generation["tools"] == [{"googleSearch": {}}]
    assert generation["generationConfig"]["thinkingConfig"]["thinking_level"] == thinking_level
    file_uris = [
        part["fileData"]["file_uri"] for turn in generation["contents"] for part in turn["parts"] if "fileData" in part
    ]
    assert file_uris == [*(video.url for video in videos[2:4]), IMAGE_URL, *(video.url for video in videos[4:])]
    assert turns[0].videos == videos[:4]
    assert (reply.tokens_used, reply.input_tokens, reply.output_tokens) == (75, 40, 10)


@pytest.mark.asyncio
async def test_summary_uses_configured_model_with_gemini_transcript_counting(
    gemini_requests: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Apply summary model changes to an existing channel with a Gemini-counted transcript."""
    monkeypatch.setattr(get_settings().keys, "claude", "test-key")
    channel = Channel("1", GEMINI_MODEL)
    await channel.append_message(1, author="Alex", timestamp=datetime.now(UTC), text="Retained message.")
    cog = object.__new__(ChatBot)
    cog.chats = Chats(CLAUDE_MODEL, "Plain voice.")
    cog.chats[channel.channel_id].set_model(GEMINI_MODEL)

    recap = LLMResponse("The answer.", tokens_used=45, input_tokens=40, output_tokens=5)
    with patch.object(LLM, "generate_response", autospec=True, return_value=recap) as generate:
        for model in ("claude-haiku-5-5", "claude-sonnet-5-6", GEMINI_MODEL):
            monkeypatch.setattr(get_settings().cogs.chatbot, "summary_model", model)
            reply = await cog._get_assitant_channel_summary(channel)  # noqa: SLF001

            summary_llm, payload = generate.await_args.args
            assert summary_llm.model == model
            assert summary_llm.system_prompt == channel.system_prompt
            transcript = json.loads(payload.text.text)
            assert transcript["transcript"][0]["text"] == "Retained message."
            assert transcript["chat_prompt"] == "Plain voice."
            assert reply is recap

    ((path, _),) = gemini_requests
    assert path.endswith(f"/{GEMINI_MODEL}:countTokens")


@pytest.mark.asyncio
async def test_chat_replays_only_the_latest_youtube_video(
    gemini_requests: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep one video through follow-ups and replace it after a successful reply."""
    chat = Chat("video-test", GEMINI_MODEL, "Plain voice.")
    monkeypatch.setattr(chat, "_log_chat", Mock())
    count = AsyncMock(return_value=5)
    monkeypatch.setattr(chat.llm, "count_tokens", count)
    chat.llm.prompt_tokens = 10
    first, latest, replacement = [VideoInput(f"https://youtu.be/{number:011d}") for number in range(3)]
    sent: list[list[str]] = []
    failed_request = 3

    async def generate(messages: list[LLMInput]) -> LLMResponse:
        payload = await chat.llm.assemble_input_payload(messages)
        sent.append(
            [part["file_data"]["file_uri"] for turn in payload for part in turn["parts"] if "file_data" in part]
        )
        if len(sent) == failed_request:
            error_message = "Provider request failed"
            raise LLMGenerationFailureError(error_message)
        input_tokens = 100 + len(sent) * 20
        return LLMResponse("Reply", tokens_used=input_tokens + 5, input_tokens=input_tokens, output_tokens=5)

    monkeypatch.setattr(chat.llm, "generate_response", generate)
    await chat.chat("Alex", LLMInput(TextInput("Original message"), videos=[first, latest]))
    await chat.chat("Alex", LLMInput(TextInput("Follow-up")))
    count.assert_not_awaited()

    await chat.chat("Alex", LLMInput(TextInput("New video"), videos=replacement))
    assert chat.messages[0].videos == [latest]
    await chat.chat("Alex", LLMInput(TextInput("Retry video"), videos=replacement))
    await chat.chat("Alex", LLMInput(TextInput("Another follow-up")))

    assert sent == [[latest.url], [latest.url], [replacement.url], [replacement.url], [replacement.url]]
    assert chat.messages[0].text.text.endswith("Original message")
    assert chat.messages[0].videos == []
    assert [video for turn in chat.messages for video in turn.videos] == [replacement]
    assert chat.messages[0].tokens == count.return_value
    assert chat.tokens == sum(turn.tokens for turn in chat.messages)
    assert [call.args[0].videos for call in count.await_args_list] == [[], []]
    assert gemini_requests == []
