from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, Mock

import disnake
import pytest

from slashbot.cogs.chatbot import cog as chatbot_cog
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import LLMGenerationFailureError, LLMResponse, load_prompt
from slashbot.settings import get_settings

if TYPE_CHECKING:
    from slashbot.bot.custom_bot import CustomInteractionBot


@pytest.fixture
def chatbot() -> ChatBot:
    """Create the cog with a stub Discord bot."""
    bot = SimpleNamespace(db=None, user=SimpleNamespace(bot=True, mention="<@1>"))
    return ChatBot(cast("CustomInteractionBot", bot))


@pytest.fixture
def message() -> Mock:
    """Create an ordinary message from a server member."""
    return Mock(
        spec=disnake.Message,
        author=SimpleNamespace(bot=False, id=2),
        guild=object(),
        channel=Mock(id=3, fetch_message=AsyncMock()),
        id=4,
        type=disnake.MessageType.default,
        webhook_id=None,
        interaction_metadata=None,
        reference=None,
        mentions=[],
        content="It is raining again.",
        clean_content="It is raining again.",
        attachments=[],
        embeds=[],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("chance", [0.0, 0.2, 1.0])
async def test_random_response_uses_configured_chance_model_and_prompt(
    chatbot: ChatBot, message: Mock, monkeypatch: pytest.MonkeyPatch, chance: float
) -> None:
    """Generate a reply to the sampled message using the standalone prompt."""
    settings = get_settings().cogs.chatbot
    monkeypatch.setattr(settings, "random_response_chance", chance)
    monkeypatch.setattr(settings, "random_response_model", "gpt-6-luna")
    sample = Mock(return_value=0.2)
    monkeypatch.setattr(chatbot_cog.random, "random", sample)
    generate = AsyncMock(return_value=LLMResponse(" really? ", tokens_used=0, input_tokens=0, output_tokens=0))
    llm = Mock(return_value=SimpleNamespace(generate_response=generate))
    monkeypatch.setattr(chatbot_cog, "LLM", llm)

    await chatbot.send_message_to_chat_assistant(message)

    assert sample.call_count == int(chance > 0)
    assert len(chatbot.chats) == 0
    if chance == 1.0:
        llm.assert_called_once_with(
            "gpt-6-luna",
            system_prompt=load_prompt("data/prompts/commands/random-response.yaml").prompt,
            allow_web_search=False,
        )
        generate.assert_awaited_once()
        assert generate.await_args.args[0].text.text == message.clean_content
        message.reply.assert_awaited_once()
        assert message.reply.await_args.args == ("really?",)
        assert message.reply.await_args.kwargs["allowed_mentions"].to_dict() == disnake.AllowedMentions.none().to_dict()
    else:
        llm.assert_not_called()
        message.reply.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["bot author", "webhook", "other bot mention", "slash command", "Markov seed", "DM"])
async def test_random_response_skips_ineligible_messages(
    chatbot: ChatBot, message: Mock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Exclude bot-directed and automated messages before rolling the chance."""
    match kind:
        case "bot author":
            message.author.bot = True
        case "webhook":
            message.webhook_id = 123
        case "other bot mention":
            message.mentions = [SimpleNamespace(bot=True)]
        case "slash command":
            message.type = disnake.MessageType.application_command
        case "Markov seed":
            monkeypatch.setattr(get_settings().cogs.markov, "enabled", True)
            message.content = "?rain"
        case "DM":
            message.guild = None
            message.channel = Mock(spec=disnake.DMChannel, id=3)
    direct = AsyncMock(return_value=LLMResponse("hi", tokens_used=0, input_tokens=0, output_tokens=0))
    monkeypatch.setattr(chatbot, "_get_assistant_response", direct)
    monkeypatch.setattr(chatbot_cog, "send_message_to_channel", AsyncMock())
    if kind == "DM":
        message.channel.typing.return_value = AsyncMock()
    monkeypatch.setattr(get_settings().cogs.chatbot, "random_response_chance", 1.0)
    sample = Mock(return_value=0.0)
    monkeypatch.setattr(chatbot_cog.random, "random", sample)

    await chatbot.send_message_to_chat_assistant(message)

    sample.assert_not_called()
    assert direct.await_count == int(kind == "DM")


@pytest.mark.asyncio
async def test_bot_mention_still_gets_direct_response(
    chatbot: ChatBot, message: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Route mentions of this bot through regular chat only."""
    message.content = "<@1> how's the weather?"
    message.mentions = [chatbot.bot.user]
    message.channel.typing.return_value = AsyncMock()
    direct = AsyncMock(return_value=LLMResponse("rainy", tokens_used=0, input_tokens=0, output_tokens=0))
    monkeypatch.setattr(chatbot, "_get_assistant_response", direct)
    send = AsyncMock()
    monkeypatch.setattr(chatbot_cog, "send_message_to_channel", send)
    sample = Mock()
    monkeypatch.setattr(chatbot_cog.random, "random", sample)

    await chatbot.send_message_to_chat_assistant(message)

    sample.assert_not_called()
    direct.assert_awaited_once_with(message)
    send.assert_awaited_once_with("rainy", message, dont_tag_user=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(("bot_author", "resolved"), [(True, True), (True, False), (False, True), (False, False)])
async def test_random_response_checks_unpinged_reply_target(
    chatbot: ChatBot, message: Mock, monkeypatch: pytest.MonkeyPatch, *, bot_author: bool, resolved: bool
) -> None:
    """Allow replies to people and skip replies to bots even with the mention turned off."""
    target = Mock(
        spec=disnake.Message, author=SimpleNamespace(bot=bot_author), webhook_id=None, interaction_metadata=None
    )
    message.type = disnake.MessageType.reply
    message.reference = SimpleNamespace(message_id=5, resolved=target if resolved else None, cached_message=None)
    message.channel.fetch_message.return_value = target
    monkeypatch.setattr(get_settings().cogs.chatbot, "random_response_chance", 1.0)
    sample = Mock(return_value=0.0)
    monkeypatch.setattr(chatbot_cog.random, "random", sample)
    generate = AsyncMock(side_effect=LLMGenerationFailureError("test failure"))
    monkeypatch.setattr(chatbot_cog, "LLM", Mock(return_value=SimpleNamespace(generate_response=generate)))

    await chatbot.send_message_to_chat_assistant(message)

    assert message.channel.fetch_message.await_count == int(not resolved)
    assert sample.call_count == int(not bot_author)
    assert generate.await_count == int(not bot_author)
    message.reply.assert_not_awaited()
