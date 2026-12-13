import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from disnake.ext import commands

from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.cogs.chatbot import cog as chatbot_cog
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.settings import get_settings


async def _autocomplete(bot: CustomInteractionBot, query: str = "") -> list[str]:
    response = AsyncMock()
    data = SimpleNamespace(
        name="select_chat_prompt",
        _get_chain_and_kwargs=lambda: ((), {}),
        focused_option=SimpleNamespace(name="prompt_name", value=query),
    )
    inter = SimpleNamespace(data=data, filled_options={"prompt_name": query}, response=response)
    await bot.process_app_command_autocompletion(inter)
    return response.autocomplete.await_args.kwargs["choices"]


async def _wait_for_choices(bot: CustomInteractionBot, expected: list[str]) -> None:
    async with asyncio.timeout(5):
        while await _autocomplete(bot) != expected:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_prompt_catalog_reloads_for_registered_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refresh the Discord choices as preset files are added, replaced, or removed."""
    monkeypatch.setattr(chatbot_cog, "_PROMPTS_DIR", tmp_path)
    monkeypatch.setattr(get_settings().keys, "gemini", "test-api-key")
    base = tmp_path / "base.yaml"
    base.write_text("name: Base\nprompt: Base prompt.\n", encoding="utf-8")
    nested = tmp_path / "commands"
    nested.mkdir()
    (nested / "hidden.yaml").write_text("name: Hidden\nprompt: Command prompt.\n", encoding="utf-8")

    bot = CustomInteractionBot(command_sync_flags=commands.CommandSyncFlags.none())
    monkeypatch.setattr(bot, "wait_until_ready", AsyncMock())
    cog = ChatBot(bot)
    bot.add_cog(cog)
    try:
        command = bot.get_slash_command("select_chat_prompt")
        assert command.body.options[0].autocomplete
        await _wait_for_choices(bot, ["Base"])

        extra = tmp_path / "extra.yaml"
        extra.write_text("name: New\nprompt: First version.\n", encoding="utf-8")
        await _wait_for_choices(bot, ["Base", "New"])
        assert await _autocomplete(bot, "nE") == ["New"]

        replacement = tmp_path / "editor-temp"
        replacement.write_text("name: Renamed\nprompt: Updated version.\n", encoding="utf-8")
        replacement.replace(extra)
        await _wait_for_choices(bot, ["Base", "Renamed"])

        inter = SimpleNamespace(
            channel=SimpleNamespace(id=1), author=SimpleNamespace(display_name="Tester"), response=AsyncMock()
        )
        await command.callback(cog, inter, "Renamed")
        assert cog.chats[1].prompt == "Updated version."

        extra.write_text("name: Renamed\nprompt: Text-only edit.\n", encoding="utf-8")
        # A change to the suggestions also lets the test observe the refreshed catalog.
        base.unlink()
        await _wait_for_choices(bot, ["Renamed"])
        await command.callback(cog, inter, "Renamed")
        assert cog.chats[1].prompt == "Text-only edit."

        extra.write_text("name: [", encoding="utf-8")
        await _wait_for_choices(bot, [])
        await command.callback(cog, inter, "Renamed")
        assert "unavailable" in inter.response.send_message.await_args.args[0]

        extra.write_text("name: Repaired\nprompt: Repaired version.\n", encoding="utf-8")
        await _wait_for_choices(bot, ["Repaired"])
        extra.unlink()
        await _wait_for_choices(bot, [])
    finally:
        watch_task = cog._prompt_watch_task  # noqa: SLF001
        bot.remove_cog(cog.qualified_name)
        if watch_task is not None:
            await asyncio.gather(watch_task, return_exceptions=True)
        await bot.close()
    assert watch_task is not None
    assert watch_task.cancelled()
