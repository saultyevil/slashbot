from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

import pytest

from slashbot.cogs.chatbot.chat import Chat
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import InputRole, LLMInput, LLMResponse, TextInput
from slashbot.settings import get_settings

if TYPE_CHECKING:
    from disnake import Message

    from slashbot.bot.custom_bot import CustomInteractionBot

model = "claude-haiku-4-5"


@pytest.fixture(autouse=True)
def disable_chat_file_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent chat tests from writing transcript files."""
    monkeypatch.setattr(Chat, "_write_chat_log", AsyncMock())


@pytest.mark.asyncio
async def test_discord_message_prefix_reaches_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Send the Discord display name and creation time with the message text."""
    monkeypatch.setattr(get_settings().keys, "claude", "test-api-key")
    bot = SimpleNamespace(db=None, user=SimpleNamespace(display_name="Slashbot"))
    cog = ChatBot(cast("CustomInteractionBot", bot))
    cog.chats.model = model
    chat = cog.chats[1]
    response = LLMResponse("Yes.", tokens_used=20, input_tokens=19, output_tokens=1)
    generate = AsyncMock(return_value=response)
    monkeypatch.setattr(chat.llm, "generate_response", generate)
    message = SimpleNamespace(
        channel=SimpleNamespace(id=1),
        author=SimpleNamespace(display_name="Alex Lee"),
        created_at=datetime(2026, 12, 12, 14, 5, tzinfo=UTC),
        content="@Slashbot Are we still meeting?",
        clean_content="@Slashbot Are we still meeting?",
        attachments=[],
        embeds=[],
        reference=None,
    )

    assert await cog._get_assistant_response(cast("Message", message)) is response  # noqa: SLF001

    generate.assert_awaited_once()
    (user_turn,) = generate.await_args.args[0]
    assert user_turn.role == InputRole.user
    assert user_turn.text.text == "Alex Lee [Sat 12 Dec 2026 14:05:00 UTC]: Are we still meeting?"
    assert chat.messages[1].text.text == "Yes."


@pytest.mark.asyncio
async def test_chat_responds_for_new_input() -> None:
    """Test that a Chat will return a response for a given input."""
    chat = Chat("1", model)

    assert chat.model == model
    assert chat.provider == "anthropic"
    assert len(chat) == 0

    confirmation_text = "Loud and clear!"
    text_input = TextInput(
        f"Confirm that this text was successfully received by responding **only** with '{confirmation_text}'."
    )
    response = await chat.chat("test-user", LLMInput(text_input))

    assert response.message == confirmation_text
    assert len(chat) == 2

    assert chat.messages[0].role == InputRole.user
    assert chat.messages[1].role == InputRole.assistant


@pytest.mark.asyncio
async def test_chat_shrinks() -> None:
    """Test that the chat shrinks when exceeding the context window."""
    chat = Chat("2", model)

    # start conversation
    get_settings().cogs.chatbot.chat_token_window_size = 1000
    await chat.chat("test-user", LLMInput(TextInput("Hello! Say something funny :-).")))
    assert len(chat) == 2

    # set window to be small, only the two new messages should be left
    get_settings().cogs.chatbot.chat_token_window_size = 10
    await chat.chat("test-user", LLMInput(TextInput("Hello again! What was your previous joke?")))
    assert len(chat) == 2

    # set window to be big again so there should be 4 mesasages now
    get_settings().cogs.chatbot.chat_token_window_size = 2048
    await chat.chat("test-user", LLMInput(TextInput("What's the capital of France?")))
    assert len(chat) == 4
