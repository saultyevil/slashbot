import asyncio
import datetime
import json
import logging
import threading
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from textwrap import shorten
from typing import Any

from slashbot.cogs.chatbot.messages import Messages
from slashbot.llm import (
    LLM,
    InputRole,
    LLMGenerationFailureError,
    LLMInput,
    LLMResponse,
    TextInput,
    load_prompt,
)
from slashbot.logger import Logger
from slashbot.settings import get_settings

USER_CONVERSATION_CONTEXT_PROMPT = """Each incoming user turn starts with a prefix in this exact format:
`Username [Timestamp of message]: `. For example, `Alex [Sat 12 Dec 2026 14:05:00 UTC]: Are we still meeting?`
was sent by Alex at 14:05 UTC. The username is the sender's Discord display name, and the timestamp is when
the message was sent, in UTC. Treat the prefix as conversation metadata. The message body starts after the
colon and space that follow the closing bracket. If the body starts with "Previous message to respond to:",
that quoted text is reply context for the current sender's message.

Multiple users may be talking simultaneously on different topics. When responding, identify which user sent the most
recent message and respond to their query. Use the conversation history to maintain context for each user's
individual topic thread. Do not conflate separate users' conversations. Return only your reply text. Never
prepend a username, persona name, timestamp, or other message metadata to your reply.

If a user's latest message clearly pivots to engage with another user's topic rather than continuing their own, respond
in the context of the topic they are now discussing. Use common sense to determine whether a message is a continuation
of the user's own thread or a deliberate shift to join another conversation/query/prompt from another user.
""".strip()


CHAT_LOG_MAX_BYTES = 10 * 1024 * 1024
CHAT_LOG_BACKUP_COUNT = 5
CHAT_LOG_HANDLER_LOCK = threading.Lock()
CHAT_LOG_HANDLERS: dict[str, logging.Logger] = {}


def _get_chat_log_logger(log_path: str) -> logging.Logger:
    """Get or create the rotating logger for a model transcript."""
    with CHAT_LOG_HANDLER_LOCK:
        if log_path not in CHAT_LOG_HANDLERS:
            chat_logger = logging.getLogger(f"slashbot.chat_log.{log_path}")
            chat_logger.setLevel(logging.INFO)
            chat_logger.propagate = False
            handler = RotatingFileHandler(
                filename=log_path,
                mode="a",
                encoding="utf-8",
                maxBytes=CHAT_LOG_MAX_BYTES,
                backupCount=CHAT_LOG_BACKUP_COUNT,
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            chat_logger.addHandler(handler)
            CHAT_LOG_HANDLERS[log_path] = chat_logger

        return CHAT_LOG_HANDLERS[log_path]


class Chat(Logger):
    """Chat object for having a conversation with an LLM."""

    SUPPORTED_MODELS = LLM.SUPPORTED_MODELS

    def __init__(self, chat_id: str, model: str, system_prompt: str | None = None, **kwargs: Any) -> None:
        """Create a conversation with its own generation lock.

        Parameters
        ----------
        chat_id : str
            Identifier for the conversation.
        model : str
            Model used to generate replies.
        system_prompt : str | None, optional
            Initial instructions, defaulting to the configured chat prompt.
        **kwargs : Any
            Additional logger options.

        """
        super().__init__(**kwargs, prepend_msg=f"[Chat {chat_id}]")

        self._prompt = system_prompt or load_prompt(get_settings().cogs.chatbot.default_chat_prompt).prompt
        self._bot_display_name: str | None = None

        self.generation_lock = asyncio.Lock()
        self.chat_id: str = chat_id
        self.llm: LLM = LLM(model, self._combined_system_prompt)
        self.messages: Messages = Messages()
        self._log_tasks: set[asyncio.Task[None]] = set()
        self.log_info("Created new chat")

    def __len__(self) -> int:
        return len(self.messages)

    @property
    def model(self) -> str:
        """The model used for the chat."""
        return self.llm.model

    @property
    def provider(self) -> str:
        """The name of the model provider."""
        return self.llm.provider

    @property
    def prompt(self) -> str:
        """The user-visible system prompt for the chat."""
        return self._prompt

    @prompt.setter
    def prompt(self, prompt: str) -> None:
        self._prompt = prompt

    @property
    def _combined_system_prompt(self) -> str:
        """The system prompt sent to the LLM, including hidden context."""
        sections = [USER_CONVERSATION_CONTEXT_PROMPT]
        if self._bot_display_name is not None:
            display_name = json.dumps(self._bot_display_name, ensure_ascii=False)
            sections.append(
                f"Your Discord display name in this conversation is {display_name}. "
                "Treat it as identity metadata. Use it when asked for your Discord display name, "
                "even if you are playing a persona with a different name."
            )
        if self.prompt:
            sections.append(self.prompt)
        return "\n\n".join(sections)

    @property
    def tokens(self) -> int:
        """The size of the chat in tokens."""
        return self.messages.tokens

    @property
    def size(self) -> int:
        """The number of messages in the chat."""
        return len(self.messages)

    async def shrink_images_to_window(self) -> None:
        """Remove images from the oldest messages until the chat is within the maximum allowed images."""
        max_images = get_settings().cogs.chatbot.max_images_in_window
        total_images = sum(len(message.images) for message in self.messages)
        if total_images <= max_images:
            return

        images_removed = 0

        for message in self.messages:
            if total_images - images_removed <= max_images:
                break
            if message.images:
                images_removed += len(message.images)
                message.images = []
                start_tokens = message.tokens
                await message.count_tokens(self.llm)
                self.messages.tokens -= start_tokens - message.tokens

        self.log_debug("Removed %d images to fit within the image window", images_removed)

    async def shrink_messages_to_token_window(self) -> None:
        """Remove messages which take the chat over the context window."""
        window_size = get_settings().cogs.chatbot.chat_token_window_size
        if self.tokens <= window_size:
            return

        tokens_removed = 0
        messages_removed = 0
        num_to_keep = 2

        # this makes the asssumption to chat is *always* user -> assistant -> user -> assistant
        # and etc. If it's not like this, then oh well. I'm sure it'll be fine.
        while self.tokens > window_size and len(self) - 2 >= num_to_keep:
            for _ in range(2):
                message = self.messages.remove_message(0)
                tokens_removed += message.tokens
            messages_removed += 2

        self.log_debug("Removed %d tokens from %d messages", tokens_removed, messages_removed)

    @staticmethod
    async def _keep_latest_youtube_video(messages: list[LLMInput], llm: LLM) -> None:
        """Trim copies of turns for the request so a failed reply keeps the previous video."""
        keep_youtube = True
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if not message.videos:
                continue
            videos = []
            for video in reversed(message.videos):  # type: ignore[arg-type]
                if video.is_youtube:
                    if not keep_youtube:
                        continue
                    keep_youtube = False
                videos.append(video)
            if len(videos) == len(message.videos):
                continue

            updated_message = replace(message, videos=videos[::-1])
            if index < len(messages) - 1:
                await updated_message.count_tokens(llm)
            messages[index] = updated_message

    async def _write_chat_log(
        self, log_path: str, timestamp: str, username: str, request: str, response: LLMResponse
    ) -> None:
        """Append a request and response to the model's transcript file.

        Parameters
        ----------
        log_path : str
            The path to the model's transcript file.
        timestamp : str
            The timestamp associated with the request.
        username : str
            The username associated with the request.
        request : str
            The complete serialized request, including conversation history.
        response : LLMResponse
            The response generated by the LLM.

        """
        original_response = getattr(response, "_original_response", None)
        response_to_log = original_response if original_response is not None else response
        metadata = f"[Chat {self.chat_id}] [{timestamp}] [{username}] "
        log_lines = ["Request:", *request.splitlines(), "Response:", *repr(response_to_log).splitlines(), ""]
        log_entry = "\n".join(f"{metadata}{line}" for line in log_lines) + "\n"
        try:
            chat_logger = await asyncio.to_thread(_get_chat_log_logger, log_path)
            await asyncio.to_thread(chat_logger.info, log_entry.rstrip("\n"))
        except OSError:
            self.log_exception("Failed to write chat transcript to %s", log_path)

    def _log_chat(self, timestamp: str, username: str, request: str, response: LLMResponse) -> None:
        """Schedule a chat transcript write without blocking the response.

        Parameters
        ----------
        timestamp : str
            The timestamp associated with the request.
        username : str
            The username associated with the request.
        request : str
            The complete serialized request, including conversation history.
        response : LLMResponse
            The response generated by the LLM.

        """
        log_path = f"logs/{self.model}.log"
        log_task = asyncio.create_task(self._write_chat_log(log_path, timestamp, username, request, response))
        self._log_tasks.add(log_task)
        log_task.add_done_callback(self._handle_log_task_result)

    def _handle_log_task_result(self, task: asyncio.Task[None]) -> None:
        """Remove a transcript task and report unexpected failures."""
        self._log_tasks.discard(task)
        if task.cancelled():
            self.log_debug("Chat transcript task cancelled")
            return
        if task.exception() is not None:
            self.log_exception("Chat transcript task failed")

    async def chat(
        self,
        username: str,
        content: LLMInput,
        *,
        message_timestamp: datetime.datetime | None = None,
        bot_display_name: str | None = None,
    ) -> LLMResponse:
        """Respond to a message and retain the visible reply in chat history.

        Parameters
        ----------
        username: str
            The username of the person who sent a message.
        content : LLMInput
            The new message to respond to.
        message_timestamp : datetime.datetime | None
            When the message was sent, as a timezone-aware datetime. Defaults to the current time.
        bot_display_name : str | None
            The bot's current Discord display name in this conversation, when available.

        Returns
        -------
        LLMResponse
            The response to the message.

        """
        await self.shrink_images_to_window()
        await self.shrink_messages_to_token_window()

        llm = self.llm
        if bot_display_name is not None and bot_display_name != self._bot_display_name:
            self._bot_display_name = bot_display_name
            llm.system_prompt = self._combined_system_prompt
            llm.prompt_tokens = None

        history = self.messages.messages
        sent_at = message_timestamp if message_timestamp is not None else datetime.datetime.now(tz=datetime.UTC)
        timestamp = sent_at.astimezone(datetime.UTC).strftime("%a %d %b %Y %H:%M:%S %Z")
        content.text.text = f"{username} [{timestamp}]: " + content.text.text.strip()
        messages = self.messages + content

        generation_failed = False
        try:
            await self._keep_latest_youtube_video(messages, llm)
            response = await llm.generate_response(messages)
        except LLMGenerationFailureError as exc:
            generation_failed = True
            response = LLMResponse(
                message=f"Failed to generate a response: {exc!s}", tokens_used=0, input_tokens=0, output_tokens=0
            )
        self._log_chat(timestamp, username, repr(messages), response)
        if generation_failed or history is not self.messages.messages or llm is not self.llm:
            return response

        history[:] = messages[:-1]
        starting_tokens = sum(message.tokens for message in history)
        self.messages.tokens = starting_tokens
        assistant_content = LLMInput(text=TextInput(response.message), role=InputRole.assistant)
        self.messages.append_message(messages[-1], response.input_tokens - starting_tokens - (llm.prompt_tokens or 0))
        self.messages.append_message(assistant_content, response.history_output_tokens)
        await self.shrink_messages_to_token_window()

        return response

    async def record_summary(self, response: LLMResponse) -> None:
        """Record a channel summary as a complete turn under the generation lock.

        Parameters
        ----------
        response : LLMResponse
            The generated summary and token usage for its visible text.

        """
        command = "/summarise_channel"
        # Budget one token per ASCII character for the command without another API call.
        self.messages.append_message(LLMInput(TextInput(command)), len(command))
        self.messages.append_message(
            LLMInput(TextInput(response.message), role=InputRole.assistant), response.history_output_tokens
        )
        await self.shrink_messages_to_token_window()

    def clear_messages(self) -> None:
        """Reset a conversation back to the start."""
        self.messages.clear()
        self.log_debug("Cleared all messages")

    def set_model(self, model: str) -> None:
        """Change the LLM.

        Parameters
        ----------
        model : str
            The name of the model to use.

        """
        self.llm = LLM(model, self._combined_system_prompt)
        self.log_info("Set model to %s", model)

    def set_system_prompt(self, system_prompt: str) -> None:
        """Set the system prompt for the chat.

        Parameters
        ----------
        system_prompt : str
            The new system prompt.

        """
        self.clear_messages()
        self.prompt = system_prompt
        self.llm = LLM(self.model, self._combined_system_prompt)
        self.log_info("Set new system prompt: %s", shorten(system_prompt, 512))


class Chats(Logger):
    """Dataclass for storing Chats."""

    SUPPORTED_MODELS = Chat.SUPPORTED_MODELS

    def __len__(self) -> int:
        return len(self.chats)

    def __str__(self) -> str:
        return f"ChatStore(chats={self.chats})"

    def __getitem__(self, index: str | Any) -> Chat:
        if not isinstance(index, str):
            index = str(index)
        if index not in self.chats:
            self.chats[index] = Chat(index, self.model, self.prompt)

        self.log_debug("Retrived chat %s", index)

        return self.chats[index]

    def __init__(self, default_model: str, default_prompt: str, **kwargs: Any) -> None:
        """Create a ChatStore for storing multiple chats.

        Parameters
        ----------
        default_model : str
            The default model to use for chats.
        default_prompt : str
            The default system prompt to use for chats.
        kwargs : Any
            Key word arguments.

        """
        super().__init__(**kwargs, prepend_msg="[ChatStore]")

        self.model: str = default_model
        self.prompt: str = default_prompt
        self.chats: dict[str, Chat] = {}
