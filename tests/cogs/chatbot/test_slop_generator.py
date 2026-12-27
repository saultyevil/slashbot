from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, Mock

import disnake
import pytest

from slashbot.cogs.chatbot import cog as chatbot_cog
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import LLMResponse, load_prompt
from slashbot.settings import get_settings

if TYPE_CHECKING:
    from slashbot.bot.custom_bot import CustomInteractionBot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("topic", "expected_prompt"),
    [
        (None, "Write a fresh slop message."),
        ("   ", "Write a fresh slop message."),
        ("  public transport  ", "Write a fresh slop message.\nTopic: public transport"),
    ],
)
async def test_slop_generator_topic(topic: str | None, expected_prompt: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Expose the optional topic and send it to the model when supplied."""
    monkeypatch.setattr(get_settings().keys, "claude", "test-api-key")
    monkeypatch.setattr(get_settings().cogs.chatbot, "slop_generator_model", "gemini-3.5-flash-lite")
    bot = cast("CustomInteractionBot", SimpleNamespace(db=None))
    cog = ChatBot(bot)
    cog.chats[1].set_model("claude-haiku-5-5")
    response = LLMResponse(message=" Generated slop. ", tokens_used=0, input_tokens=0, output_tokens=0)
    generate = AsyncMock(return_value=response)
    llm = Mock(return_value=SimpleNamespace(generate_response=generate))
    monkeypatch.setattr(chatbot_cog, "LLM", llm)

    commands = {command.name: command for command in cog.get_slash_commands()}
    assert "slop" not in commands
    command = commands["slop_generator"]
    (topic_option,) = command.body.options
    assert topic_option.name == "topic"
    assert topic_option.type == disnake.OptionType.string
    assert not topic_option.required

    inter = SimpleNamespace(
        channel=SimpleNamespace(id=1), response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock()
    )
    await command.callback(cog, inter, topic)

    llm.assert_called_once_with(
        "gemini-3.5-flash-lite",
        system_prompt=load_prompt("data/prompts/commands/slop.yaml").prompt,
        allow_web_search=False,
    )
    generate.assert_awaited_once()
    assert generate.await_args.args[0].text.text == expected_prompt
    inter.response.defer.assert_awaited_once()
    inter.edit_original_response.assert_awaited_once()
    assert inter.edit_original_response.await_args.kwargs["content"] == "Generated slop."


@pytest.mark.asyncio
async def test_slop_generator_reloads_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the current prompt and configured model on each invocation."""
    prompt_path = tmp_path / "slop.yaml"
    monkeypatch.setattr(chatbot_cog, "_SLOP_PROMPT_PATH", prompt_path)
    monkeypatch.setattr(get_settings().keys, "claude", "test-api-key")
    cog = ChatBot(cast("CustomInteractionBot", SimpleNamespace(db=None)))
    generate = AsyncMock(
        return_value=LLMResponse(message="Generated slop.", tokens_used=0, input_tokens=0, output_tokens=0)
    )
    llm = Mock(return_value=SimpleNamespace(generate_response=generate))
    monkeypatch.setattr(chatbot_cog, "LLM", llm)
    inter = SimpleNamespace(
        channel=SimpleNamespace(id=1), response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock()
    )

    await ChatBot.slop_generator.callback(cog, inter, None)
    assert (
        inter.edit_original_response.await_args.kwargs["content"] == "Couldn't load the slop prompt. Try again later."
    )
    llm.assert_not_called()

    for prompt, model in (("First prompt.", "claude-haiku-5-5"), ("Edited prompt.", "gemini-3.5-flash-lite")):
        prompt_path.write_text(f"name: slop\nprompt: {prompt}\n", encoding="utf-8")
        monkeypatch.setattr(get_settings().cogs.chatbot, "slop_generator_model", model)
        await ChatBot.slop_generator.callback(cog, inter, None)
        llm.assert_called_with(model, system_prompt=prompt, allow_web_search=False)
