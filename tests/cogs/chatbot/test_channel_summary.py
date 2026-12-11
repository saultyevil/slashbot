"""Tests for the channel summary prompt and input limit."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from disnake import Message, MessageType

from slashbot.cogs.chatbot.channel import Channel, Channels
from slashbot.cogs.chatbot.chat import Chats
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import LLMResponse
from slashbot.settings import get_settings

TEST_WINDOW_SIZE = 100
EARLY_TIMESTAMP = datetime(2026, 11, 28, 10, tzinfo=UTC)
LATE_TIMESTAMP = datetime(2026, 12, 1, 15, tzinfo=UTC)


@pytest.fixture
def channel(monkeypatch: pytest.MonkeyPatch) -> Channel:
    """Create a channel with a dummy API key."""
    monkeypatch.setattr(get_settings().keys, "claude", "test-api-key")
    return Channel("1", "claude-haiku-5-5")


@pytest.mark.asyncio
async def test_summary_sends_chat_prompt_and_ordered_transcript(
    channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generate once with the retained transcript and the active chat prompt."""
    recorded_messages = 2
    monkeypatch.setattr(get_settings().cogs.chatbot, "channel_token_window_size", TEST_WINDOW_SIZE)
    count = AsyncMock(return_value=20)
    recap = LLMResponse(message="They're shipping it.", tokens_used=0, input_tokens=0, output_tokens=0)
    generate = AsyncMock(return_value=recap)
    monkeypatch.setattr(channel.llm, "count_tokens", count)
    monkeypatch.setattr(channel.llm, "generate_response", generate)

    cog = object.__new__(ChatBot)
    cog.chats = Chats(channel.model, "Default voice.")
    cog.channels = Channels(channel.model)
    cog.channels.channels[channel.channel_id] = channel
    chat_prompt = "Plainspoken and dry."
    cog.chats[channel.channel_id].set_system_prompt(chat_prompt)
    first = {"author": "Alex", "timestamp": EARLY_TIMESTAMP.isoformat(), "text": "Early discussion\nMore detail."}
    latest = {"author": "Sam", "timestamp": LATE_TIMESTAMP.isoformat(), "text": "They agreed to ship it."}

    for message_id, entry, created_at in [(2, latest, LATE_TIMESTAMP), (1, first, EARLY_TIMESTAMP)]:
        message = SimpleNamespace(
            id=message_id,
            type=MessageType.default,
            channel=SimpleNamespace(id=int(channel.channel_id)),
            author=SimpleNamespace(display_name=entry["author"]),
            created_at=created_at,
            content=entry["text"],
            clean_content=entry["text"],
        )
        await cog.track_channel_message(cast("Message", message))

    assert await cog._get_assitant_channel_summary(channel) is recap  # noqa: SLF001

    assert count.await_count == recorded_messages
    generate.assert_awaited_once()
    assert json.loads(generate.await_args.args[0].text.text) == {
        "chat_prompt": chat_prompt,
        "transcript": [first, latest],
    }
    assert [message.entry for message in channel.messages] == [first, latest]


@pytest.mark.asyncio
async def test_channel_buffer_trims_even_with_two_messages(channel: Channel, monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforce the retention window when only one old message can be removed."""
    monkeypatch.setattr(get_settings().cogs.chatbot, "channel_token_window_size", TEST_WINDOW_SIZE)
    monkeypatch.setattr(channel.llm, "count_tokens", AsyncMock(return_value=60))
    await channel.append_message(2, author="Sam", timestamp=LATE_TIMESTAMP, text="Latest message")
    await channel.append_message(1, author="Alex", timestamp=EARLY_TIMESTAMP, text="Early discussion")

    assert [message.message_id for message in channel.messages] == [2]
