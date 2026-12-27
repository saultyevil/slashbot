import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

import pytest
from disnake import Permissions

from slashbot.cogs.chatbot.chat import Chat
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import InputRole, LLMInput, LLMResponse, TextInput
from slashbot.settings import get_settings

if TYPE_CHECKING:
    from disnake import Message

    from slashbot.bot.custom_bot import CustomInteractionBot

MESSAGES_PER_TURN = 2
model = "claude-haiku-5-5"


@pytest.fixture(autouse=True)
def disable_chat_file_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent chat tests from writing transcript files."""
    monkeypatch.setattr(Chat, "_write_chat_log", AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("guild_id", "administrator", "allowed"), [(1, True, True), (1, False, False), (None, True, False)]
)
async def test_set_chat_model_requires_server_administrator(
    monkeypatch: pytest.MonkeyPatch, guild_id: int | None, *, administrator: bool, allowed: bool
) -> None:
    """Require the Administrator permission even if Discord dispatches the command.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Supply a dummy Anthropic API key.
    guild_id : int | None
        The server ID, or None for a direct message.
    administrator : bool
        Whether Discord reports the Administrator permission for the caller.
    allowed : bool
        Whether the model change should succeed.

    """
    monkeypatch.setattr(get_settings().keys, "claude", "test-api-key")
    cog = ChatBot(cast("CustomInteractionBot", SimpleNamespace(db=None)))
    cog.chats.model = model
    command = ChatBot.set_chat_model
    assert command.body.default_member_permissions == Permissions(administrator=True)
    assert command.body.contexts.guild
    assert not command.body.contexts.bot_dm
    assert not command.body.contexts.private_channel

    inter = SimpleNamespace(
        guild_id=guild_id,
        permissions=Permissions(administrator=administrator, manage_guild=True),
        author=SimpleNamespace(display_name="Alex"),
        channel=SimpleNamespace(id=1),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        edit_original_response=AsyncMock(),
    )
    new_model = "claude-sonnet-5-6"
    await command.callback(cog, inter, new_model)

    if allowed:
        assert cog.chats[1].model == new_model
        inter.response.defer.assert_awaited_once_with(ephemeral=True)
        inter.edit_original_response.assert_awaited_once()
    else:
        assert len(cog.chats) == 0
        inter.response.send_message.assert_awaited_once_with(
            "Only server administrators can change the chat model.", ephemeral=True
        )
        inter.response.defer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("nickname", "expected_bot_name"), [(None, "Slashbot"), ("Quiz Bot", "Quiz Bot")])
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("<@1> Are we still meeting?", "Are we still meeting?"),
        ("Wow, **<@1>** has fallen behind in slopmaster", "Wow, **@{name}** has fallen behind in slopmaster"),
        ("<@!1> hello <@1>", "hello @{name}"),
        ("@SlashbotFan", "@SlashbotFan"),
    ],
)
async def test_discord_message_prefix_reaches_model(
    monkeypatch: pytest.MonkeyPatch, nickname: str | None, expected_bot_name: str, content: str, expected: str
) -> None:
    """Send the user's message prefix and the bot's display name to the model."""
    monkeypatch.setattr(get_settings().keys, "claude", "test-api-key")
    bot = SimpleNamespace(db=None, user=SimpleNamespace(display_name="Slashbot", id=1, mention="<@1>"))
    cog = ChatBot(cast("CustomInteractionBot", bot))
    cog.chats.model = model
    chat = cog.chats[1]
    response = LLMResponse("Yes.", tokens_used=20, input_tokens=19, output_tokens=1)
    generate = AsyncMock(return_value=response)
    monkeypatch.setattr(chat.llm, "generate_response", generate)
    message = SimpleNamespace(
        channel=SimpleNamespace(id=1),
        guild=SimpleNamespace(me=SimpleNamespace(display_name=nickname)) if nickname is not None else None,
        author=SimpleNamespace(display_name="Alex Lee"),
        created_at=datetime(2026, 12, 12, 14, 5, tzinfo=UTC),
        content=content,
        clean_content=content.replace("<@!1>", "<@1>").replace("<@1>", f"@{expected_bot_name}"),
        attachments=[],
        embeds=[],
        reference=None,
    )

    assert await cog._get_assistant_response(cast("Message", message)) is response  # noqa: SLF001

    generate.assert_awaited_once()
    (user_turn,) = generate.await_args.args[0]
    assert user_turn.role == InputRole.user
    assert user_turn.text.text == f"Alex Lee [Sat 12 Dec 2026 14:05:00 UTC]: {expected.format(name=expected_bot_name)}"
    assert chat.messages[1].text.text == "Yes."
    assert f'Your Discord display name in this conversation is "{expected_bot_name}".' in chat.llm.system_prompt

    chat.llm.prompt_tokens = 10
    bot_in_conversation = message.guild.me if message.guild is not None else bot.user
    bot_in_conversation.display_name = "New Display Name"
    await cog._get_assistant_response(cast("Message", message))  # noqa: SLF001

    assert 'Your Discord display name in this conversation is "New Display Name".' in chat.llm.system_prompt
    assert f'"{expected_bot_name}"' not in chat.llm.system_prompt
    assert chat.llm.prompt_tokens is None
    assert generate.await_args.args[0][0] is user_turn


@pytest.mark.asyncio
@pytest.mark.live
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
    assert len(chat) == MESSAGES_PER_TURN

    assert chat.messages[0].role == InputRole.user
    assert chat.messages[1].role == InputRole.assistant


@pytest.mark.asyncio
@pytest.mark.live
async def test_chat_shrinks() -> None:
    """Test that the chat shrinks when exceeding the context window."""
    chat = Chat("2", model)

    # start conversation
    get_settings().cogs.chatbot.chat_token_window_size = 1000
    await chat.chat("test-user", LLMInput(TextInput("Hello! Say something funny :-).")))
    assert len(chat) == MESSAGES_PER_TURN

    # set window to be small, only the two new messages should be left
    get_settings().cogs.chatbot.chat_token_window_size = 10
    await chat.chat("test-user", LLMInput(TextInput("Hello again! What was your previous joke?")))
    assert len(chat) == MESSAGES_PER_TURN

    # set window to be big again so there should be 4 mesasages now
    get_settings().cogs.chatbot.chat_token_window_size = 2048
    await chat.chat("test-user", LLMInput(TextInput("What's the capital of France?")))
    assert len(chat) == 2 * MESSAGES_PER_TURN


@pytest.mark.asyncio
async def test_generation_is_serial_per_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow another channel to reply while two turns queue in one conversation.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Replace live model calls with controlled replies.

    """
    monkeypatch.setattr(get_settings().keys, "claude", "test-api-key")
    bot = SimpleNamespace(db=None, user=SimpleNamespace(display_name="Slashbot", id=1, mention="<@1>"))
    cog = ChatBot(cast("CustomInteractionBot", bot))
    cog.chats.model = model
    started = asyncio.Event()
    release = asyncio.Event()
    reply = LLMResponse("Yes.", tokens_used=20, input_tokens=19, output_tokens=1)

    async def wait_for_release(_messages: list[LLMInput]) -> LLMResponse:
        """Hold generation until the other channel has replied.

        Parameters
        ----------
        _messages : list[LLMInput]
            Conversation passed to the model.

        Returns
        -------
        LLMResponse
            Fixed reply for the blocked channel.

        """
        started.set()
        await release.wait()
        return reply

    generate = AsyncMock(side_effect=wait_for_release)
    monkeypatch.setattr(cog.chats[1].llm, "generate_response", generate)
    monkeypatch.setattr(cog.chats[2].llm, "generate_response", AsyncMock(return_value=reply))
    fields = {
        "guild": None,
        "author": SimpleNamespace(display_name="Alex"),
        "created_at": datetime.now(UTC),
        "content": "Hi",
        "clean_content": "Hi",
        "attachments": [],
        "embeds": [],
        "reference": None,
    }
    first, other = [cast("Message", SimpleNamespace(channel=SimpleNamespace(id=i), **fields)) for i in (1, 2)]
    respond = cog._get_assistant_response  # noqa: SLF001
    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        tasks.create_task(respond(first))
        await started.wait()
        queued = tasks.create_task(respond(first))
        independent = tasks.create_task(respond(other))
        assert await independent is reply
        assert not queued.done()
        generate.assert_awaited_once()
        release.set()
    assert queued.result() is reply
    assert len(generate.await_args.args[0]) == MESSAGES_PER_TURN + 1
