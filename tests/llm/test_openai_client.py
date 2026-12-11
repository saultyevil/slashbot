import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from openai import AsyncOpenAI

from slashbot.cogs.chatbot.chat import Chat
from slashbot.llm import LLM, ImageInput, LLMGenerationFailureError, LLMInput, TextInput, VideoInput
from slashbot.llm.clients import openai as openai_client
from slashbot.settings import get_settings


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "effort"), [("gpt-6.2-sol", "low"), ("gpt-6-luna", "none")])
async def test_openai_chat_requests(monkeypatch: pytest.MonkeyPatch, model: str, effort: str) -> None:
    """Verify SDK requests, vision, token accounting, and conversation history through Chat."""
    requests = []
    counted_tokens = 10

    def handle_request(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path == "/v1/responses/input_tokens":
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": counted_tokens})
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "A cat."}]}],
                "usage": {"input_tokens": 50, "output_tokens": 5, "total_tokens": 55},
            },
        )

    settings = get_settings()
    monkeypatch.setattr(settings.keys, "openai", "test-key")
    monkeypatch.setattr(Chat, "_write_chat_log", AsyncMock())
    async with AsyncOpenAI(
        api_key="test-key", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    ) as sdk:
        constructor = Mock(return_value=sdk)
        monkeypatch.setattr(openai_client, "AsyncOpenAI", constructor)
        chat = Chat("openai-test", model, system_prompt="Describe images.")
        constructor.assert_called_once_with(api_key="test-key")
        assert chat.provider == "openai"
        assert model in Chat.SUPPORTED_MODELS

        image_input = LLMInput(
            TextInput("What is in the images?"),
            images=[
                ImageInput("https://example.com/cat.png"),
                ImageInput("https://example.com/cat.jpg", b64image="Y2F0"),
            ],
            videos=VideoInput("https://example.com/cat.mp4"),
        )
        assert await chat.llm.count_tokens(image_input) == counted_tokens
        first = await chat.chat("test-user", image_input)
        await chat.chat("test-user", LLMInput(TextInput("What animal did you see?")))

    assert first.message == "A cat."
    assert (first.tokens_used, first.input_tokens, first.output_tokens) == (55, 50, 5)
    assert chat.llm.prompt_tokens == counted_tokens
    assert [path for path, _ in requests] == [
        "/v1/responses/input_tokens",
        "/v1/responses/input_tokens",
        "/v1/responses",
        "/v1/responses",
    ]
    expected_images = [
        {"type": "input_image", "image_url": "https://example.com/cat.png", "detail": "auto"},
        {"type": "input_image", "image_url": "data:image/jpeg;base64,Y2F0", "detail": "auto"},
    ]
    assert requests[0][1]["input"][0]["content"][1:] == expected_images
    assert requests[2][1]["input"][0]["content"][1:] == expected_images
    assert requests[3][1]["input"][1] == {"role": "assistant", "content": "A cat."}
    for _, body in requests:
        assert body["model"] == model
        assert body["reasoning"] == {"effort": effort}
        assert "tools" not in body
    for _, body in requests[2:]:
        assert body["instructions"].endswith("Describe images.")
        assert body["max_output_tokens"] == settings.cogs.chatbot.max_output_tokens
        assert body["store"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "body"), [(400, {"error": {"message": "bad request"}}), (200, {"output": []})])
async def test_openai_generation_failures(monkeypatch: pytest.MonkeyPatch, status: int, body: dict) -> None:
    """Translate provider errors and missing output into the shared generation error."""
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    async with AsyncOpenAI(api_key="test-key", http_client=httpx.AsyncClient(transport=transport)) as sdk:
        monkeypatch.setattr(openai_client, "AsyncOpenAI", lambda **_: sdk)
        llm = LLM("gpt-6-luna")
        with pytest.raises(LLMGenerationFailureError, match="OpenAI"):
            await llm.generate_response(LLMInput(TextInput("Hello")))
