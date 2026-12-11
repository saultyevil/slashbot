from collections.abc import Sequence

import disnake

from slashbot.logger import Logger
from slashbot.settings import get_settings

LOGGER = Logger(prepend_msg="[Messages]")


async def is_reply_to_slash_command_response(message: disnake.Message) -> bool:
    """Check if a message is a reply to a slash command response.

    Parameters
    ----------
    message : disnake.Message
        The message to inspect for a slash command reference.

    Returns
    -------
    bool
        True if the message is a reply to a slash command interaction
        response, False otherwise.

    Notes
    -----
    Returns False early if the message has no reference, if the referenced
    message cannot be found, or if it carries no interaction metadata.

    """
    if not message.reference:
        return False

    reference = message.reference
    if reference.cached_message:
        old_message = reference.cached_message
        LOGGER.log_debug("Used cached message reference: message=%s", message.id)
    else:
        old_message = await message.channel.fetch_message(reference.message_id)
        LOGGER.log_debug("Fetched message reference: message=%s", reference.message_id)
    if not old_message or not old_message.interaction_metadata:
        return False
    return old_message.interaction_metadata.type == disnake.InteractionType.application_command


def split_text_into_chunks(text: str, chunk_length: int) -> list[str]:
    """Split a string into chunks no longer than chunk_length, preserving sentences.

    The function attempts to break at sentence-ending punctuation ('.',
    '!', '?'). If no such boundary is found within the allowed length,
    it breaks at exactly chunk_length.

    Parameters
    ----------
    text : str
        The input text to split.
    chunk_length : int
        Maximum character length of each chunk.

    Returns
    -------
    list of str
        Ordered list of text chunks, each at most chunk_length characters.

    """
    chunks = []
    current_chunk = ""
    while len(text) > 0:
        end_index = min(len(text), chunk_length)
        while end_index > 0 and text[end_index - 1] not in (".", "!", "?"):
            end_index -= 1
        if end_index == 0:
            end_index = chunk_length
        current_chunk += text[:end_index]
        text = text[end_index:]
        if len(text) == 0 or len(current_chunk) + len(text) > chunk_length:
            chunks.append(current_chunk)
            current_chunk = ""
    return chunks


async def send_message_to_channel(
    message: str,
    obj: disnake.Message | disnake.ApplicationCommandInteraction,
    *,
    dont_tag_user: bool = False,
    trailing_lines: Sequence[str] = (),
) -> list[disnake.Message]:
    """Send a message to the channel associated with a Discord object.

    If the message exceeds the configured character limit, it is split via
    `split_text_into_chunks` and sent as multiple consecutive messages.
    The author mention is prepended to the first chunk only.

    Parameters
    ----------
    message : str
        The text content to send.
    obj : disnake.Message or disnake.ApplicationCommandInteraction
        The Discord object whose channel and author are used as the send
        target and mention source respectively.
    dont_tag_user : bool, optional
        When True, the author mention is omitted from all messages.
        Defaults to False.
    trailing_lines : Sequence[str], optional
        Append lines such as source links, starting a new chunk when needed.

    Returns
    -------
    list of disnake.Message
        All message objects sent to the channel, in order.

    """

    async def _reply(obj: disnake.Message | disnake.ApplicationCommandInteraction, message: str) -> disnake.Message:
        if isinstance(obj, disnake.Message) and isinstance(obj.channel, disnake.TextChannel):
            sent = await obj.reply(f"{message}")
        else:
            mention = obj.author.mention if not dont_tag_user else ""
            sent = await obj.channel.send(f"{mention} {message}")
        return sent

    sent_messages = []
    max_length = get_settings().discord.max_chars
    chunks = split_text_into_chunks(message, max_length) if len(message) > max_length else [message]
    for line in trailing_lines:
        if len(line) > max_length:
            continue
        if len(chunks[-1]) + len(line) + 1 > max_length:
            chunks.append(line)
        else:
            chunks[-1] += f"\n{line}"
    if len(chunks) > 1:
        for i, chunk in enumerate(chunks):
            if i == 0:
                sent = await _reply(obj, chunk)
            else:
                sent = await obj.channel.send(f"{chunk}")
            sent_messages.append(sent)
    else:
        sent_messages.append(await _reply(obj, message))
    LOGGER.log_debug("Sent message response: chunks=%d length=%d", len(sent_messages), len(message))
    return sent_messages
