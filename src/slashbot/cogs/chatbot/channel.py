import json
from bisect import insort
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from slashbot.llm import (
    LLM,
    LLMInput,
    LLMResponse,
    TextInput,
    load_prompt,
)
from slashbot.logger import Logger
from slashbot.settings import get_settings


@dataclass(frozen=True)
class ChannelMessage:
    """A counted transcript entry with its Discord message ID for sorting."""

    message_id: int
    entry: dict[str, str]
    tokens: int


class Channel(Logger):
    """Channel class for creating summaries of Discord channels."""

    SUPPORTED_MODELS = LLM.SUPPORTED_MODELS

    def __init__(self, channel_id: str, model: str, **kwargs: Any) -> None:
        """Create a channel summary."""
        super().__init__(**kwargs, prepend_msg=f"[Channel {channel_id}]")

        system_prompt = load_prompt("data/prompts/commands/summarise.yaml")

        self.channel_id: str = channel_id
        self.llm: LLM = LLM(model, system_prompt=system_prompt.prompt, allow_web_search=False)
        self._summary_llm = self.llm

        self.messages: list[ChannelMessage] = []
        self._tokens = 0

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
    def system_prompt(self) -> str:
        """The system prompt for the chat."""
        return self.llm.system_prompt if self.llm.system_prompt else ""

    @property
    def tokens(self) -> int:
        """The size of the chat in tokens."""
        return self._tokens

    @property
    def size(self) -> int:
        """The number of messages in the chat."""
        return len(self.messages)

    def shrink_messages_to_token_window(self) -> None:
        """Remove messages which take the message log over the context window."""
        window_size = get_settings().cogs.chatbot.channel_token_window_size
        if self.tokens <= window_size:
            return

        tokens_removed = 0
        messages_removed = 0
        while self.tokens > window_size and self.messages:
            message = self.messages.pop(0)
            self._tokens -= message.tokens
            tokens_removed += message.tokens
            messages_removed += 1

        self.log_debug("Removed %d tokens from %d messages", tokens_removed, messages_removed)

    async def append_message(self, message_id: int, *, author: str, timestamp: datetime, text: str) -> None:
        """Record a message with its original author and creation time."""
        entry = {"author": author, "timestamp": timestamp.isoformat(), "text": text}
        tokens = await self.llm.count_tokens(LLMInput(TextInput(json.dumps(entry, ensure_ascii=False))))
        # Token counts can finish out of order. Discord message IDs sort by creation time.
        insort(self.messages, ChannelMessage(message_id, entry, tokens), key=lambda message: message.message_id)
        self._tokens += tokens
        self.shrink_messages_to_token_window()

    async def summarise(self, chat_prompt: str = "") -> LLMResponse:
        """Summarise recent messages with the configured model in the channel's chat voice.

        Parameters
        ----------
        chat_prompt : str
            The regular chat prompt that guides the summary's voice.

        Returns
        -------
        LLMResponse
            The generated summary and token usage.

        Raises
        ------
        LLMGenerationFailureError
            If the model fails to generate a summary.
        ValueError
            If the configured summary model is unsupported.

        """
        # Keep the transcript tokenizer stable as the configured summary model changes.
        model = get_settings().cogs.chatbot.summary_model.strip()
        if model == self.model:
            self._summary_llm = self.llm
        elif model != self._summary_llm.model:
            self._summary_llm = LLM(model, system_prompt=self.system_prompt, allow_web_search=False)

        transcript = [message.entry for message in self.messages]
        payload = json.dumps({"chat_prompt": chat_prompt, "transcript": transcript}, ensure_ascii=False)
        response = await self._summary_llm.generate_response(LLMInput(TextInput(payload)))

        self.log_debug("Channel summary generated: messages=%d", len(transcript))
        return response


class Channels(Logger):
    """Dataclass for storing Chats."""

    SUPPORTED_MODELS = Channel.SUPPORTED_MODELS

    def __len__(self) -> int:
        return len(self.channels)

    def __str__(self) -> str:
        return f"Channels(channels={self.channels})"

    def __getitem__(self, index: str | Any) -> Channel:
        if not isinstance(index, str):
            index = str(index)
        if index not in self.channels:
            self.channels[index] = Channel(index, self.model)

        self.log_debug("Retrived channel %s", index)

        return self.channels[index]

    def __init__(self, default_model: str, **kwargs: Any) -> None:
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
        self.channels: dict[str, Channel] = {}
