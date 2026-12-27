"""Tests for the channel summary prompt and input limit."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

import pytest
from disnake import Message, MessageType

from slashbot.cogs.chatbot import cog as chatbot_cog
from slashbot.cogs.chatbot.channel import Channel, Channels
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import InputRole, LLMGenerationFailureError, LLMInput, LLMResponse, TextInput
from slashbot.settings import get_settings

if TYPE_CHECKING:
    from slashbot.bot.custom_bot import CustomInteractionBot

TEST_WINDOW_SIZE = 100
EARLY_TIMESTAMP = datetime(2026, 11, 28, 10, tzinfo=UTC)
LATE_TIMESTAMP = datetime(2026, 12, 1, 15, tzinfo=UTC)


@pytest.fixture
def channel(monkeypatch: pytest.MonkeyPatch) -> Channel:
    """Create a channel with a dummy API key."""
    monkeypatch.setattr(get_settings().keys, "claude", "test-api-key")
    monkeypatch.setattr(get_settings().cogs.chatbot, "summary_model", "claude-haiku-5-5")
    return Channel("1", "claude-haiku-5-5")


@pytest.mark.asyncio
async def test_summary_sends_chat_prompt_and_ordered_transcript(
    channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generate from the retained transcript and expose the recap to the next regular reply."""
    recorded_messages = 2
    monkeypatch.setattr(get_settings().cogs.chatbot, "channel_token_window_size", TEST_WINDOW_SIZE)
    count = AsyncMock(return_value=20)
    recap = LLMResponse(
        message="They're shipping it.", tokens_used=300, input_tokens=290, output_tokens=10, reasoning_tokens=5
    )
    generate = AsyncMock(return_value=recap)
    monkeypatch.setattr(channel.llm, "count_tokens", count)
    monkeypatch.setattr(channel.llm, "generate_response", generate)

    cog = ChatBot(cast("CustomInteractionBot", SimpleNamespace(db=None)))
    cog.chats.model = channel.model
    cog.channels = Channels(channel.model)
    cog.channels.channels[channel.channel_id] = channel
    chat_prompt = "Plainspoken and dry."
    chat = cog.chats[channel.channel_id]
    chat.set_system_prompt(chat_prompt)
    chat_generate = AsyncMock(side_effect=[LLMResponse("Yes.", 30, 28, 2), LLMResponse("Ship it.", 70, 67, 3)])
    monkeypatch.setattr(chat.llm, "generate_response", chat_generate)
    monkeypatch.setattr(chat, "_write_chat_log", AsyncMock())
    await chat.chat("Alex", LLMInput(TextInput("Are you there?")), message_timestamp=EARLY_TIMESTAMP)
    previous_turn = chat.messages.messages.copy()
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

    inter = SimpleNamespace(
        channel=SimpleNamespace(id=int(channel.channel_id)),
        response=SimpleNamespace(defer=AsyncMock()),
        delete_original_response=AsyncMock(),
    )
    send = AsyncMock()
    monkeypatch.setattr(chatbot_cog, "send_message_to_channel", send)
    await ChatBot.summarise_channel.callback(cog, inter)
    send.assert_awaited_once_with(recap.message, inter)

    assert count.await_count == recorded_messages
    generate.assert_awaited_once()
    assert json.loads(generate.await_args.args[0].text.text) == {
        "chat_prompt": chat_prompt,
        "transcript": [first, latest],
    }
    assert [message.entry for message in channel.messages] == [first, latest]
    assert not cog.chats[2].messages.messages

    await chat.chat("Sam", LLMInput(TextInput("What did we decide?")), message_timestamp=LATE_TIMESTAMP)

    history = chat_generate.await_args.args[0]
    assert history[:2] == previous_turn
    command, summary, follow_up = history[2:]
    assert command.role == InputRole.user
    assert command.text.text == "/summarise_channel"
    assert summary.role == InputRole.assistant
    assert summary.text.text == recap.message
    assert summary.tokens == recap.output_tokens - recap.reasoning_tokens
    assert follow_up.text.text.endswith("What did we decide?")


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [LLMGenerationFailureError("Provider unavailable"), LLMResponse(" ", 0, 0, 0)])
async def test_summary_without_text_leaves_chat_history_empty(
    channel: Channel, monkeypatch: pytest.MonkeyPatch, result: Exception | LLMResponse
) -> None:
    """Keep provider failures and blank summaries out of regular chat history."""
    cog = ChatBot(cast("CustomInteractionBot", SimpleNamespace(db=None)))
    cog.chats.model = channel.model
    generate = AsyncMock(side_effect=result) if isinstance(result, Exception) else AsyncMock(return_value=result)
    monkeypatch.setattr(channel.llm, "generate_response", generate)

    response = await cog._get_assitant_channel_summary(channel)  # noqa: SLF001

    expected = "Failed to generate a channel summary" if isinstance(result, Exception) else result.message
    assert response.message == expected
    assert not cog.chats[channel.channel_id].messages.messages


@pytest.mark.asyncio
async def test_channel_buffer_trims_even_with_two_messages(channel: Channel, monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforce the retention window when only one old message can be removed."""
    monkeypatch.setattr(get_settings().cogs.chatbot, "channel_token_window_size", TEST_WINDOW_SIZE)
    monkeypatch.setattr(channel.llm, "count_tokens", AsyncMock(return_value=60))
    await channel.append_message(2, author="Sam", timestamp=LATE_TIMESTAMP, text="Latest message")
    await channel.append_message(1, author="Alex", timestamp=EARLY_TIMESTAMP, text="Early discussion")

    assert [message.message_id for message in channel.messages] == [2]
