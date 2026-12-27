import asyncio
import random
import re
import time
from pathlib import Path
from textwrap import shorten

import disnake
from disnake.ext import commands
from watchdog.observers import Observer

from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.bot.custom_cog import CustomCog
from slashbot.bot.custom_command import slash_command_with_cooldown
from slashbot.cogs.markov.cog import SEED_WORD_PATTERN
from slashbot.llm import LLM, ImageInput, LLMGenerationFailureError, LLMInput, TextInput, VideoInput, load_prompt
from slashbot.llm.models import LLMResponse
from slashbot.messages import is_reply_to_slash_command_response, send_message_to_channel
from slashbot.profiler import profile
from slashbot.settings import get_settings
from slashbot.watchers import PromptDirectoryWatcher

from .channel import Channel, Channels
from .chat import Chats

YOUTUBE_LINK_RE = re.compile(
    r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?[^\s<>]*v=|shorts/|live/)|youtu\.be/)[\w-]{11}[^\s<>]*",
    re.IGNORECASE,
)
_PROMPTS_DIR = Path("data/prompts")
_SLOP_PROMPT_PATH = _PROMPTS_DIR / "commands/slop.yaml"
_RANDOM_RESPONSE_PROMPT_PATH = _PROMPTS_DIR / "commands/random-response.yaml"
_MAX_PROMPT_CHOICES = 25
_MAX_PROMPT_NAME_LENGTH = 100


class ChatBot(CustomCog):
    """AI chatbot cog for Discord."""

    def __init__(self, bot: CustomInteractionBot) -> None:
        """Initialise the channel conversations and prompt catalogue.

        Parameters
        ----------
        bot : CustomInteractionBot
            The running bot instance.

        """
        super().__init__(bot)

        settings = get_settings().cogs.chatbot
        default_prompt = load_prompt(settings.default_chat_prompt)
        self.chats = Chats(settings.default_model, default_prompt.prompt)
        self.channels = Channels(settings.default_model)
        self._available_prompts: dict[str, str] = {}
        self._prompt_watch_task: asyncio.Task[None] | None = None

    async def cog_load(self) -> None:
        """Start the prompt watcher when the cog loads."""
        await super().cog_load()
        if not self._unloaded:
            self._prompt_watch_task = asyncio.create_task(self._watch_prompt_catalog())

    def cog_unload(self) -> None:
        """Stop the prompt watcher when the cog unloads."""
        super().cog_unload()
        if self._prompt_watch_task is not None:
            self._prompt_watch_task.cancel()

    # Listeners ----------------------------------------------------------------

    @commands.Cog.listener("on_message")
    async def track_channel_message(self, message: disnake.Message) -> None:
        """Record an incoming message in the channel's conversation history.

        Application command messages and messages with no text content are
        ignored.

        Parameters
        ----------
        message : disnake.Message
            The Discord message received by the on_message event.

        """
        if message.type in [disnake.MessageType.application_command]:
            return
        if not message.content:
            return

        await self.channels[message.channel.id].append_message(
            message.id,
            author=message.author.display_name,
            timestamp=message.created_at,
            text=message.clean_content,
        )

    @commands.Cog.listener("on_message")
    async def send_message_to_chat_assistant(self, message: disnake.Message) -> None:
        """Decide whether and how to respond to an incoming message.

        Ignores messages from bots. Ignores replies to slash command responses
        unless the bot is explicitly mentioned. Responds directly when
        mentioned or messaged in a DM; otherwise responds randomly according to
        the configured random response chance.

        Parameters
        ----------
        message : disnake.Message
            The Discord message received by the on_message event.

        """
        if message.author.bot:
            return
        bot_mentioned = self.bot.user in message.mentions
        message_in_dm = isinstance(message.channel, disnake.channel.DMChannel)

        if bot_mentioned or message_in_dm:
            mentioned_in_message = self.bot.user.mention in message.content
            if await is_reply_to_slash_command_response(message) and not mentioned_in_message:
                return
            self.log_debug(
                "Chat response requested: channel=%s message=%s author=%s dm=%s attachments=%d",
                message.channel.id,
                message.id,
                message.author.id,
                message_in_dm,
                len(message.attachments),
            )
            async with message.channel.typing():
                response = await self._get_assistant_response(message)
                await send_message_to_channel(response.message, message, dont_tag_user=message_in_dm)
            self.log_info(
                "Chat response sent: channel=%s message=%s input_tokens=%d output_tokens=%d",
                message.channel.id,
                message.id,
                response.input_tokens,
                response.output_tokens,
            )
        else:
            await self._maybe_send_random_response(message)

    # Methods

    async def _watch_prompt_catalog(self) -> None:
        """Load the presets initially and reload them after Watchdog events."""
        changed = asyncio.Event()
        observer = Observer()
        observer.schedule(
            PromptDirectoryWatcher(asyncio.get_running_loop(), changed.set),
            path=str(_PROMPTS_DIR.absolute()),
        )
        startup = asyncio.create_task(asyncio.to_thread(observer.start))
        try:
            try:
                await asyncio.shield(startup)
            except OSError:
                self.log_exception("Could not watch the chat prompts directory")
                await self._refresh_prompt_catalog()
                return

            while True:
                changed.clear()
                await self._refresh_prompt_catalog()
                await changed.wait()
                # Coalesce the events emitted by a single editor save.
                await asyncio.sleep(0.1)
        finally:
            # If the cog unloads during startup, wait for the thread before stopping it.
            await asyncio.gather(startup, return_exceptions=True)
            if observer.is_alive():
                await asyncio.to_thread(observer.stop)
                await asyncio.to_thread(observer.join)

    async def _refresh_prompt_catalog(self) -> None:
        """Read a fresh catalog off the event loop and publish it as a whole."""
        try:
            self._available_prompts = await asyncio.to_thread(self._load_available_prompts)
        except OSError:
            self.log_exception("Could not scan the chat prompts directory")

    def _load_available_prompts(self) -> dict[str, str]:
        """Load a complete catalog while skipping invalid presets.

        Returns
        -------
        dict[str, str]
            Prompt text keyed by the names shown in Discord.

        """
        prompts = {}
        for path in sorted(_PROMPTS_DIR.glob("*.yaml")):
            if not path.is_file():
                continue
            try:
                prompt = load_prompt(path)
            except Exception:  # noqa: BLE001, S112
                # load_prompt logs malformed, unreadable, and missing files.
                continue
            name = prompt.name.capitalize()
            if 0 < len(name) <= _MAX_PROMPT_NAME_LENGTH:
                prompts[name] = prompt.prompt
            else:
                self.log_warning("Prompt name is outside Discord's length limit: %s", path)
        return prompts

    async def _is_eligible_for_random_response(self, message: disnake.Message) -> bool:
        """Check whether an incoming message is eligible for a random reply.

        Parameters
        ----------
        message : disnake.Message
            The incoming message to check after direct chat requests have been handled.

        Returns
        -------
        bool
            Whether the message is part of an ordinary server conversation between users.

        """
        # Consider ordinary server messages and replies. Skip DMs, system events,
        # application commands, webhook posts, and messages that mention a bot.
        if (
            message.guild is None
            or message.type not in (disnake.MessageType.default, disnake.MessageType.reply)
            or message.webhook_id is not None
            or any(user.bot for user in message.mentions)
        ):
            return False

        # A ?seed message already requests a response from the Markov cog when enabled.
        if get_settings().cogs.markov.enabled and SEED_WORD_PATTERN.match(message.content.strip()):
            return False

        # Only replies have a conversation target left to check.
        if message.type != disnake.MessageType.reply:
            return True

        reference = message.reference
        # Without a message ID, we can't tell who the reply is directed at.
        if reference is None or reference.message_id is None:
            return False

        referenced = reference.resolved or reference.cached_message
        # Fetch the target only if Discord omitted it and it isn't cached.
        if referenced is None:
            try:
                referenced = await message.channel.fetch_message(reference.message_id)
            except disnake.HTTPException:
                return False

        # Require a real message from a person. This excludes deleted-message
        # placeholders, bots with reply pings disabled, webhooks, and interaction responses.
        return (
            isinstance(referenced, disnake.Message)
            and not referenced.author.bot
            and referenced.webhook_id is None
            and referenced.interaction_metadata is None
        )

    async def _maybe_send_random_response(self, message: disnake.Message) -> None:
        """Sample an eligible message and generate a standalone reply.

        Parameters
        ----------
        message : disnake.Message
            The incoming message to consider for a random reply.

        """
        settings = get_settings()
        chance = settings.cogs.chatbot.random_response_chance
        if chance == 0 or not await self._is_eligible_for_random_response(message) or random.random() >= chance:
            return

        try:
            prompt = await asyncio.to_thread(load_prompt, _RANDOM_RESPONSE_PROMPT_PATH)
        except Exception:  # noqa: BLE001
            self.log_exception("Failed to load the random response prompt")
            return

        content = LLMInput(
            text=TextInput(message.clean_content.strip() or "[Message has no text]"),
            images=await self._get_images_in_message(message),
            videos=await self._get_videos_in_message(message),
        )
        try:
            llm = LLM(settings.cogs.chatbot.random_response_model, system_prompt=prompt.prompt, allow_web_search=False)
            response = await llm.generate_response(content)
        except (ValueError, LLMGenerationFailureError) as exc:
            self.log_warning("Random response generation failed: %s", exc)
            return

        reply = response.message.strip()
        if reply:
            max_chars = min(settings.discord.max_chars, 2000)
            reply = shorten(reply, width=max_chars, placeholder="…") if len(reply) > max_chars else reply
            await message.reply(reply, allowed_mentions=disnake.AllowedMentions.none())

    @profile
    async def _get_assitant_channel_summary(self, channel: Channel) -> LLMResponse:
        """Generate a channel summary and record it in the regular chat history.

        Parameters
        ----------
        channel : Channel
            The channel object for the channel to summarise.

        Returns
        -------
        LLMResponse
            The channel summary or a failure message for Discord.

        """
        chat = self.chats[channel.channel_id]
        async with chat.generation_lock:
            history = chat.messages.messages
            try:
                response = await channel.summarise(chat.prompt)
            except (ValueError, LLMGenerationFailureError) as exc:
                self.log_warning("Channel summary generation failed: channel=%s error=%s", channel.channel_id, exc)
                return LLMResponse(
                    "Failed to generate a channel summary", tokens_used=0, input_tokens=0, output_tokens=0
                )

            if response.message.strip() and history is chat.messages.messages:
                await chat.record_summary(response)
            return response

    @profile
    async def _get_assistant_response(self, message: disnake.Message) -> LLMResponse:
        """Generate one reply at a time per conversation.

        Parameters
        ----------
        message : disnake.Message
            The message for the chat assistant to respond to.

        Returns
        -------
        LLMResponse
            The response from the assistant.

        """
        started = time.perf_counter()
        content = LLMInput(
            text=await self._get_text_in_message(message),
            images=await self._get_images_in_message(message),
            videos=await self._get_videos_in_message(message),
        )

        if message.reference:
            referenced_message = await self._get_referenced_message(message)
            if referenced_message != message:
                text_input_for_reference = await self._get_text_in_message(referenced_message)
                text_input_for_reference.text = f'Previous message to respond to: "{text_input_for_reference.text}"\n'
                content = (
                    LLMInput(
                        text=text_input_for_reference,
                        images=await self._get_images_in_message(referenced_message),
                        videos=await self._get_videos_in_message(referenced_message),
                    )
                    + content
                )

        chat = self.chats[message.channel.id]
        async with chat.generation_lock:
            bot_member = message.guild.me if message.guild is not None else None
            bot_user = bot_member or self.bot.user
            response = await chat.chat(
                message.author.display_name,
                content,
                message_timestamp=message.created_at,
                bot_display_name=bot_user.display_name,
            )

        self.log_debug(
            "Chat response generated: channel=%s duration=%.2fs images=%d videos=%d",
            message.channel.id,
            time.perf_counter() - started,
            len(content.images),
            len(content.videos),
        )

        return response

    async def _get_referenced_message(self, message: disnake.Message) -> disnake.Message:
        """Fetch the message referenced by a reply, falling back to the original.

        Attempts to use the cached reference first; if unavailable, fetches
        the message from the Discord API. Returns message unchanged if the
        reference cannot be resolved.

        Parameters
        ----------
        message : disnake.Message
            The message that contains a reply reference.

        Returns
        -------
        disnake.Message
            The referenced message, or message itself if resolution fails.

        """
        message_reference = message.reference
        if not message_reference:
            return message
        previous_message = message_reference.cached_message
        if not previous_message:
            try:
                channel = await self.bot.fetch_channel(message_reference.channel_id)
                if not isinstance(channel, disnake.TextChannel | disnake.DMChannel):
                    return message
                if not message_reference.message_id:
                    return message
                previous_message = await channel.fetch_message(message_reference.message_id)
            except disnake.NotFound:
                return message

        return previous_message

    async def _get_text_in_message(self, message: disnake.Message) -> TextInput:
        """Extract text, removing only a leading mention of this bot.

        Parameters
        ----------
        message : Message
            The Discord message to read.

        Returns
        -------
        TextInput
            Clean message text with any later mentions preserved.

        """
        text = message.clean_content
        user = self.bot.user
        if message.content.startswith((user.mention, f"<@!{user.id}>")):
            member = message.guild.me if message.guild else user
            text = text.removeprefix(f"@{member.display_name}").lstrip()
        return TextInput(text)

    async def _get_images_in_message(self, message: disnake.Message) -> list[ImageInput]:
        """Extract image attachments and embeds from a Discord message.

        Use HTTPS image URLs with a known MIME type when preferred.
        Download other images, skipping individual downloads that fail.

        Parameters
        ----------
        message : Message
            The Discord message to inspect for image content.

        Returns
        -------
        list[ImageInput]
            ImageInput instances for every image attachment or embed found in
            the message.

        """
        images = [
            ImageInput(a.url, mime_type=a.content_type.split(";", 1)[0])
            for a in message.attachments
            if a.content_type and a.content_type.startswith("image/")
        ]
        images.extend(ImageInput(e.url) for e in message.embeds if e.type == "image" and e.url)
        prefer_urls = get_settings().cogs.chatbot.prefer_image_urls
        available_images = []
        for image in images:
            if not (prefer_urls and image.url.startswith("https://") and (image.mime_type or "").startswith("image/")):
                try:
                    await image.download_and_encode()
                except Exception as exc:  # noqa: BLE001
                    self.log_warning("Image download failed: message=%s error=%s", message.id, type(exc).__name__)
                    continue
            available_images.append(image)
        return available_images

    async def _get_videos_in_message(self, message: disnake.Message) -> list[VideoInput]:
        """Extract YouTube videos from video embeds and links in a Discord message.

        Raw video file attachments are excluded to avoid the cost of
        downloading and encoding them.

        Parameters
        ----------
        message : Message
            The Discord message to inspect for video embeds.

        Returns
        -------
        list[VideoInput]
            VideoInput instances for every video embed found in the message.

        """
        urls = [e.url for e in message.embeds if e.type == "video" and e.url]
        urls.extend(YOUTUBE_LINK_RE.findall(message.content))

        return [VideoInput(url) for url in dict.fromkeys(urls)]

    # Commands -----------------------------------------------------------------

    @slash_command_with_cooldown(
        name="slop_generator",
        description="Generate needlessly verbose prose on a topic",
        rate=1,
        per=60,
    )
    async def slop_generator(
        self,
        inter: disnake.ApplicationCommandInteraction,
        topic: str | None = commands.Param(default=None, description="What the slop should be about"),
    ) -> None:
        """Generate deliberately verbose prose using the configured slop model.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            The slash command interaction.
        topic : str | None
            The optional topic for the generated prose.

        """
        await inter.response.defer()
        try:
            system_prompt = await asyncio.to_thread(load_prompt, _SLOP_PROMPT_PATH)
        except Exception:  # noqa: BLE001
            await inter.edit_original_response(content="Couldn't load the slop prompt. Try again later.")
            return

        settings = get_settings()
        topic = topic.strip() if topic else None
        prompt = "Write a fresh slop message."
        if topic:
            prompt += f"\nTopic: {topic}"
        try:
            llm = LLM(
                settings.cogs.chatbot.slop_generator_model, system_prompt=system_prompt.prompt, allow_web_search=False
            )
            response = await llm.generate_response(LLMInput(TextInput(prompt)))
        except (ValueError, LLMGenerationFailureError) as exc:
            self.log_warning("Slop generation failed: %s", exc)
            message = ""
        else:
            message = response.message.strip()

        max_chars = min(settings.discord.max_chars, 2000)
        if len(message) > max_chars:
            message = shorten(message, width=max_chars, placeholder="…")
        await inter.edit_original_response(
            content=message or "Couldn't generate a slop message. Try again later.",
            allowed_mentions=disnake.AllowedMentions.none(),
        )

    @slash_command_with_cooldown(
        name="summarise_channel",
        description="Generate a summary of the messages in the channel",
        contexts=disnake.InteractionContextTypes(guild=True),
        rate=1,
        per=60,
    )
    @profile
    async def summarise_channel(self, inter: disnake.ApplicationCommandInteraction) -> None:
        """Summarise the channel and add the recap to its regular chat history.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            The slash command interaction.

        """
        channel = self.channels[inter.channel.id]
        if len(channel) == 0:
            await inter.response.send_message("There are no messages to summarise.", ephemeral=True)
            return

        await inter.response.defer(ephemeral=True)
        response = await self._get_assitant_channel_summary(channel)

        await inter.delete_original_response()
        await send_message_to_channel(response.message, inter)

    @slash_command_with_cooldown(name="reset_chat", description="Reset the history of the chat assistant")
    async def reset_chat(self, inter: disnake.ApplicationCommandInteraction) -> None:
        """Clear the AI conversation history for the current channel.

        The system prompt is preserved; only the message history is reset.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            The slash command interaction.

        """
        chat = self.chats[inter.channel.id]
        chat.clear_messages()
        await inter.response.send_message(
            f"Conversation history has been reset with prompt: {shorten(chat.prompt, 1500)}",
            ephemeral=True,
        )

    @slash_command_with_cooldown(
        name="select_chat_prompt",
        description="Select a pre-made system prompt for the chat assistant",
    )
    async def select_chat_prompt(
        self,
        inter: disnake.ApplicationCommandInteraction,
        prompt_name: str = commands.Param(description="The name of the prompt to use"),
    ) -> None:
        """Set the system prompt from a pre-defined list of named prompts.

        Resets conversation history as a side effect.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            The slash command interaction.
        prompt_name : str
            The name of the desired preset in the current catalog.

        """
        prompt = self._available_prompts.get(prompt_name)
        if prompt is None:
            await inter.response.send_message(
                "That prompt is unavailable. Choose a current preset or use /set_custom_chat_prompt.",
                ephemeral=True,
            )
            return
        chat = self.chats[inter.channel.id]
        chat.set_system_prompt(prompt)
        self.log_info("%s set new prompt [%s]: %s", inter.author.display_name, prompt_name, prompt)
        await inter.response.send_message(
            f"Conversation history been reset and system prompt set to:\n> {shorten(prompt, 1500)}",
            ephemeral=True,
        )

    @select_chat_prompt.autocomplete("prompt_name")
    async def autocomplete_chat_prompt(self, _inter: disnake.ApplicationCommandInteraction, query: str) -> list[str]:
        """Suggest prompt names from the current catalog.

        Parameters
        ----------
        _inter : disnake.ApplicationCommandInteraction
            The autocomplete interaction.
        query : str
            The text entered for the prompt name so far.

        Returns
        -------
        list[str]
            Matching prompt names, up to Discord's choice limit.

        """
        query = query.casefold()
        matches = sorted((name for name in self._available_prompts if query in name.casefold()), key=str.casefold)
        return matches[:_MAX_PROMPT_CHOICES]

    @slash_command_with_cooldown(
        name="set_chat_model",
        description="Set the LLM for regular chat replies",
        contexts=disnake.InteractionContextTypes(guild=True),
        default_member_permissions=disnake.Permissions(administrator=True),
    )
    async def set_chat_model(
        self,
        inter: disnake.ApplicationCommandInteraction,
        model_name: str = commands.Param(choices=Chats.SUPPORTED_MODELS, description="The model to use"),
    ) -> None:
        """Let server administrators switch the channel's model for regular chat replies.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            The slash command interaction.
        model_name : str
            The identifier of the model to switch to; must be one of
            SUPPORTED_MODELS.

        """
        if inter.guild_id is None or not inter.permissions.administrator:
            await inter.response.send_message("Only server administrators can change the chat model.", ephemeral=True)
            return

        await inter.response.defer(ephemeral=True)
        chat = self.chats[inter.channel.id]
        original_model = chat.model
        chat.set_model(model_name)
        self.log_info("%s set new model: %s", inter.author.display_name, model_name)
        await inter.edit_original_response(content=f"LLM model updated from {original_model} to {model_name}.")

    @slash_command_with_cooldown(
        name="set_custom_chat_prompt",
        description="Set a system prompt for the chat assistant",
    )
    async def set_custom_chat_prompt(
        self,
        inter: disnake.ApplicationCommandInteraction,
        prompt: str = commands.Param(description="The prompt to set", max_length=1950),
    ) -> None:
        """Set a free-text system prompt for the current channel.

        Resets conversation history as a side effect.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            The slash command interaction.
        prompt : str
            The custom system prompt text, up to 1950 characters.

        """
        chat = self.chats[inter.channel.id]
        chat.set_system_prompt(prompt)
        self.log_info("%s set new prompt: %s", inter.author.display_name, prompt)
        await inter.response.send_message(
            f"Conversation history been reset and system prompt set to:\n> {shorten(prompt, 1500)}",
            ephemeral=True,
        )

    @slash_command_with_cooldown(
        name="show_chat_prompt",
        description="Display the current system prompt and other details from the chat assistant",
    )
    async def show_chat_prompt(self, inter: disnake.ApplicationCommandInteraction) -> None:
        """Display the current model, token usage, and system prompt.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            The slash command interaction.

        """
        chat = self.chats[inter.channel.id]
        response = f"**Model:** {chat.model}\n**Token size:** {chat.tokens}\n**Prompt:**\n> {
            shorten(chat.prompt, 1500) if chat.prompt else 'No system prompt has been set'
        }\n"
        await inter.response.send_message(response, ephemeral=True)
