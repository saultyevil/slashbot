import json

import httpx
import pytest
from anthropic import AsyncAnthropic

from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.llm import LLM, ImageInput, LLMInput, TextInput
from slashbot.llm.clients import claude as claude_client
from slashbot.settings import get_settings


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "thinking", "output_config"),
    [("claude-sonnet-5-6", "adaptive", {"effort": "low"}), ("claude-haiku-5-5", "disabled", None)],
)
async def test_claude_vision_request_uses_supported_thinking(
    monkeypatch: pytest.MonkeyPatch, model: str, thinking: str, output_config: dict[str, str] | None
) -> None:
    """Expose each model in Discord and send valid thinking and image parameters through the SDK."""
    requests = []
    visible_tokens = 5
    thinking_tokens = 15 if thinking == "adaptive" else 0

    def handle_request(request: httpx.Request) -> httpx.Response:
        """Capture the SDK request and return a text reply.

        Parameters
        ----------
        request : httpx.Request
            The HTTP request sent to the mock Claude API.

        Returns
        -------
        httpx.Response
            A successful Messages API response.

        """
        requests.append(json.loads(request.content))
        content = [{"type": "text", "text": "A "}, {"type": "text", "text": "cat."}]
        usage = {"input_tokens": 20, "output_tokens": visible_tokens + thinking_tokens}
        if thinking_tokens:
            content.insert(0, {"type": "thinking", "thinking": "", "signature": "test"})
            usage["output_tokens_details"] = {"thinking_tokens": thinking_tokens}
        return httpx.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": content,
                "stop_reason": "end_turn",
                "usage": usage,
            },
        )

    async with AsyncAnthropic(
        api_key="test-key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle_request), trust_env=False),
    ) as sdk:
        monkeypatch.setattr(claude_client, "AsyncAnthropic", lambda **_: sdk)
        llm = LLM(model)
        image = ImageInput("https://example.org/cat.png")
        reply = await llm.generate_response(LLMInput(TextInput("Describe the image."), images=image))

    (body,) = requests
    assert model in {choice.value for choice in ChatBot.set_chat_model.body.options[0].choices}
    assert body["model"] == model
    assert body["thinking"] == {"type": thinking}
    assert body.get("output_config") == output_config
    assert body["max_tokens"] == get_settings().cogs.chatbot.max_output_tokens
    assert body["messages"][0]["content"][1] == {"type": "image", "source": {"type": "url", "url": image.url}}
    assert reply.message == "A cat."
    assert reply.output_tokens == visible_tokens + thinking_tokens
    assert reply.history_output_tokens == visible_tokens


@pytest.mark.live
@pytest.mark.asyncio
async def test_claude_generation() -> None:
    """Test that text generation works for the Claude client."""
    client = LLM("claude-haiku-5-5")

    assert client.provider == "anthropic"

    confirmation_text = "Loud and clear!"
    text_input = TextInput(
        f"Confirm that this text was successfully received by responding **only** with '{confirmation_text}'."
    )

    response = await client.generate_response(LLMInput(text_input))
    assert response.message == confirmation_text


@pytest.mark.live
@pytest.mark.asyncio
async def test_claude_count_tokens() -> None:
    """Tests whether the count tokens API is working."""
    client = LLM("claude-haiku-5-5")

    confirmation_text = "Loud and clear!"
    text_input = TextInput(
        f"Confirm that this text was successfully received by responding **only** with '{confirmation_text}'."
    )
    tokens = await client.count_tokens(LLMInput(text_input))
    assert tokens > 0
