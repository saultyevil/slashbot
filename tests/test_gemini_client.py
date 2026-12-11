"""Offline tests for Gemini requests and Discord chatbot integration."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio
from google import genai
from google.genai import types

from slashbot.cogs.chatbot.channel import Channel
from slashbot.cogs.chatbot.chat import Chats
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import LLM, ImageInput, InputRole, LLMInput, LLMResponse, TextInput, VideoInput
from slashbot.logger import Logger
from slashbot.settings import get_settings

if TYPE_CHECKING:
    from disnake import Message

CLAUDE_MODEL = "claude-haiku-5-5"
GEMINI_MODEL = "gemini-3.8-flash"
SOURCE_URL = "https://example.org/source"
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
            candidate["groundingMetadata"] = {
                "webSearchQueries": ["query"],
                "groundingChunks": [{"web": {"uri": SOURCE_URL}}, {"web": {"uri": SOURCE_URL}}],
            }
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
async def test_gemini_limits_videos_and_reports_grounding_and_total_usage(
    gemini_requests: list[tuple[str, dict[str, Any]]],
) -> None:
    """Use the same capped payload for counting and generation."""
    videos = [VideoInput(f"https://youtu.be/{number:011d}") for number in range(12)]
    turns = [
        LLMInput(TextInput("Old videos."), videos=videos[:4]),
        LLMInput(TextInput("Old response."), role=InputRole.assistant),
        LLMInput(TextInput("New videos."), videos=videos[4:], images=ImageInput(IMAGE_URL)),
    ]
    llm = LLM(GEMINI_MODEL)
    await llm.count_tokens(turns)
    reply = await llm.generate_response(turns)

    count, generation = (body for _, body in gemini_requests)
    assert count["contents"] == generation["contents"]
    assert generation["tools"] == [{"googleSearch": {}}]
    file_uris = [
        part["fileData"]["file_uri"] for turn in generation["contents"] for part in turn["parts"] if "fileData" in part
    ]
    assert file_uris == [*(video.url for video in videos[2:4]), IMAGE_URL, *(video.url for video in videos[4:])]
    assert turns[0].videos == videos[:4]
    assert reply.source_urls == (SOURCE_URL,)
    assert (reply.tokens_used, reply.input_tokens, reply.output_tokens) == (75, 40, 10)


@pytest.mark.asyncio
async def test_summary_uses_selected_chat_model_without_search(
    gemini_requests: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switch summary generation to Gemini and preserve the buffered transcript."""
    monkeypatch.setattr(get_settings().keys, "claude", "test-key")
    channel = Channel("1", CLAUDE_MODEL)
    monkeypatch.setattr(channel.llm, "count_tokens", AsyncMock(return_value=5))
    await channel.append_message(1, author="Alex", timestamp=datetime.now(UTC), text="Retained message.")
    cog = object.__new__(ChatBot)
    cog.chats = Chats(CLAUDE_MODEL, "Plain voice.")
    cog.chats[channel.channel_id].set_model(GEMINI_MODEL)

    reply = await cog._get_assitant_channel_summary(channel)  # noqa: SLF001

    path, body = gemini_requests[-1]
    assert path.endswith(f"/{GEMINI_MODEL}:generateContent")
    assert "tools" not in body
    transcript = json.loads(body["contents"][0]["parts"][0]["text"])
    assert transcript["transcript"][0]["text"] == "Retained message."
    assert transcript["chat_prompt"] == "Plain voice."
    assert reply.message == "The answer."


@pytest.mark.asyncio
async def test_discord_keeps_a_source_link_intact_when_the_reply_fills_a_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Send a grounding link in the next Discord message if needed."""
    max_chars = get_settings().discord.max_chars
    text = "a" * (max_chars - 30)
    reply = LLMResponse(text, 75, 40, 10, source_urls=(SOURCE_URL,))
    bot_user = SimpleNamespace(mention="<@1234>")
    send = AsyncMock()
    message = SimpleNamespace(
        id=1,
        reference=None,
        author=SimpleNamespace(id=2, bot=False, mention="<@2>"),
        channel=SimpleNamespace(id=3, send=send, typing=MagicMock()),
        mentions=[bot_user],
        content=bot_user.mention,
        attachments=[],
    )
    cog = object.__new__(ChatBot)
    Logger.__init__(cog)
    monkeypatch.setattr(cog, "bot", SimpleNamespace(user=bot_user), raising=False)
    monkeypatch.setattr(cog, "_get_assistant_response", AsyncMock(return_value=reply))

    await cog.send_message_to_chat_assistant(cast("Message", message))

    assert [call.args[0] for call in send.await_args_list] == [f"<@2> {text}", f"[Source 1](<{SOURCE_URL}>)"]
