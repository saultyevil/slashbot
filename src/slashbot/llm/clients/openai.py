import time
from typing import Any, ClassVar

from openai import APIError, AsyncOpenAI, omit
from openai.types.shared_params import Reasoning

from slashbot.llm.models import (
    ImageInput,
    InputRole,
    LLMGenerationFailureError,
    LLMInput,
    LLMResponse,
    TextInput,
    VideoInput,
)
from slashbot.settings import get_settings

from .abstract_client import AbstractClient


class OpenAIClient(AbstractClient):
    """OpenAI Responses client for text generation and image inputs."""

    REASONING: ClassVar[dict[str, Reasoning]] = {
        "gpt-6.2-sol": {"effort": "low"},
        "gpt-6-luna": {"effort": "none"},
    }
    VISION_MODELS = tuple(REASONING)
    SEARCH_MODELS = ()
    AUDIO_MODELS = ()
    VIDEO_MODELS = ()

    SUPPORTED_MODELS = VISION_MODELS

    def __init__(self, **kwargs: Any) -> None:
        """Initialise the OpenAI client with the configured API key."""
        super().__init__(**kwargs)

        self.provider = "openai"
        self._client = AsyncOpenAI(api_key=get_settings().keys.openai)

    def _create_image_input_object(self, model: str, images: ImageInput | list[ImageInput]) -> list[dict]:
        """Format remote or base64-encoded images for the Responses API."""
        if model not in self.VISION_MODELS:
            return []
        if not isinstance(images, list):
            images = [images]

        return [
            {
                "type": "input_image",
                "image_url": f"data:{image.mime_type};base64,{image.b64image}" if image.b64image else image.url,
                "detail": "auto",
            }
            for image in images
        ]

    def _create_text_input_object(self, text: TextInput) -> dict:
        """Format a text content block."""
        return {"type": "input_text", "text": text.text}

    def _construct_final_payload(
        self, role: InputRole, text_content: dict, image_content: dict | list[dict], video_content: dict | list[dict]
    ) -> dict:
        """Format a conversation turn with its role and attachments."""
        if not image_content and not video_content:
            return {"role": role.value, "content": text_content["text"]}
        return {"role": role.value, "content": [text_content, *image_content, *video_content]}

    def _create_video_input_object(self, model: str, videos: VideoInput | list[VideoInput]) -> list[dict]:  # noqa: ARG002
        """Omit unsupported video inputs."""
        return []

    async def count_tokens(self, model: str, content: LLMInput | list[LLMInput]) -> int:
        """Count tokens for text and image inputs using the model's API."""
        payload = self.transform_input_to_payload(model, content)
        try:
            response = await self._client.responses.input_tokens.count(
                model=model,
                input=payload,
                reasoning=self.REASONING[model],
            )
        except APIError as exc:
            error_message = f"OpenAI API failed to count tokens: {exc}"
            self.log_exception("%s", error_message)
            raise LLMGenerationFailureError(error_message) from exc

        return response.input_tokens

    async def generate_response(
        self,
        model: str,
        content: LLMInput | list[LLMInput],
        system_prompt: str | None = None,
    ) -> LLMResponse:
        """Generate a text response and report the model's token usage."""
        started = time.perf_counter()
        payload = self.transform_input_to_payload(model, content)

        try:
            response = await self._client.responses.create(
                model=model,
                input=payload,
                instructions=system_prompt or omit,
                max_output_tokens=get_settings().cogs.chatbot.max_output_tokens,
                reasoning=self.REASONING[model],
                store=False,
            )
        except APIError as exc:
            error_message = f"OpenAI API failed to generate a response: {exc}"
            self.log_exception("%s", error_message)
            raise LLMGenerationFailureError(error_message) from exc

        message = response.output_text
        usage = response.usage
        if not message or usage is None:
            error_message = "OpenAI did not return a text response with token usage."
            self.log_warning("%s model=%s status=%s", error_message, model, response.status)
            raise LLMGenerationFailureError(error_message)

        self.log_info(
            "OpenAI request completed: model=%s duration=%.2fs input_tokens=%d output_tokens=%d",
            model,
            time.perf_counter() - started,
            usage.input_tokens,
            usage.output_tokens,
        )
        return LLMResponse(
            message=message,
            tokens_used=usage.total_tokens,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            _original_response=response,
        )
