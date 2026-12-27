import time
from typing import Any

import anthropic
from anthropic import AsyncAnthropic, Omit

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


class ClaudeClient(AbstractClient):
    """Claude client for text generation."""

    ## class variables

    VISION_MODELS = ("claude-haiku-5-5", "claude-sonnet-5-6")
    SEARCH_MODELS = ()
    AUDIO_MODELS = ()
    VIDEO_MODELS = ()

    SUPPORTED_MODELS = VISION_MODELS

    ## magic methods

    def __init__(self, **kwargs: dict[str, Any]) -> None:
        """Initialise a Claude client with the given arguments."""
        super().__init__(**kwargs)

        self.provider = "anthropic"
        self._client = AsyncAnthropic(api_key=get_settings().keys.claude)

    ## private member functions

    def _create_image_input_object(self, model: str, images: ImageInput | list[ImageInput]) -> dict | list[dict]:
        """Create a payload for an image request.

        Parameters
        ----------
        model : str
            The name of the model.
        images : VisionImage | list[VisionImage]
            The image(s) to format into a payload.

        Returns
        -------
        dict | list[dict]
            The correctly formatted payload for image inputs.

        """
        if model not in self.VISION_MODELS:
            return []
        if not isinstance(images, list):
            images = [images]
        return [
            {
                "type": "image",
                "source": (
                    {"type": "base64", "media_type": image.mime_type, "data": image.b64image}
                    if image.b64image
                    else {"type": "url", "url": image.url}
                ),
            }
            for image in images
        ]

    def _create_text_input_object(self, text: TextInput) -> dict:
        """Create a payload for a text request.

        Parameters
        ----------
        text : str | list[str]
            The text messages(s) to format into a payload.

        Returns
        -------
        dict
            The correctly formatted payload for text input.

        """
        return {"type": "text", "text": text.text}

    def _construct_final_payload(
        self, role: InputRole, text_content: dict, image_content: dict | list[dict], video_content: dict | list[dict]
    ) -> dict:
        """Create a payload for a payload, including text, images and videos.

        Parameters
        ----------
        role : InputRole
            The role of the input, e.g. user or assistant
        text_content : str | list[str]
            The text messages(s) to add to the payload.
        image_content : VisionImage | list[VisionImage]
            The image(s) to add to the payload.
        video_content : VisionVideo | list[VisionVideo]
            The videos(s) to add to the  payload.

        Returns
        -------
        dict
            The correctly formatted payload for all inputs.

        """
        return {"role": role.value, "content": [text_content, *image_content, *video_content]}

    def _create_video_input_object(self, model: str, videos: VideoInput | list[VideoInput]) -> dict | list[dict]:
        """Return an empty payload because Claude does not support video input.

        Parameters
        ----------
        model : str
            The name of the model.
        videos : VideoInput | list[VideoInput]
            Video inputs required by the shared client interface.

        Returns
        -------
        dict | list[dict]
            An empty list.

        """
        del model, videos
        return []

    async def _send_request(
        self,
        model: str,
        content: dict | list[dict],
        system_prompt: str | None = None,
    ) -> LLMResponse:
        """Send a request with the model's supported thinking configuration.

        Parameters
        ----------
        model : str
            The model to use.
        content : dict | list[dict]
            The payload to send to the API client.
        system_prompt : str | None
            The optional system prompt to use.

        Returns
        -------
        LLMResponse
            The response returned from the API client.

        Raises
        ------
        LLMGenerationFailureError
            If the request fails or the provider returns no text.

        """
        request_started = time.perf_counter()
        content_count = len(content) if isinstance(content, list) else 1
        self.log_debug("Sending Claude request: model=%s messages=%d", model, content_count)

        adaptive_thinking = model == "claude-sonnet-5-6"
        try:
            response = await self._client.messages.create(
                model=model,
                messages=content,  # type: ignore
                thinking={"type": "adaptive"} if adaptive_thinking else {"type": "disabled"},
                output_config={"effort": "low"} if adaptive_thinking else Omit(),
                max_tokens=get_settings().cogs.chatbot.max_output_tokens,
                system=system_prompt if system_prompt else Omit(),
            )
        except Exception as exc:
            error_message = f"Claude API failed to generate response due to exception: {exc}"
            self.log_exception("%s", error_message)
            raise LLMGenerationFailureError(error_message) from exc

        if not response.content:
            error_message = "A valid response was not generated by the Anthropic client."
            self.log_error("Claude returned no content for model %s: %s", model, response)
            raise LLMGenerationFailureError(error_message)

        text_response = "".join(
            block.text for block in response.content if isinstance(block, anthropic.types.TextBlock)
        )
        if not text_response.strip():
            error_message = "A text response was not generated"
            self.log_warning("Claude returned no text content for model %s", model)
            raise LLMGenerationFailureError(error_message)

        self.log_info(
            "Claude request completed: model=%s duration=%.2fs input_tokens=%d output_tokens=%d",
            model,
            time.perf_counter() - request_started,
            response.usage.input_tokens,
            response.usage.output_tokens,
        )

        # The SDK may expose the provider's token breakdown as an extra field.
        output_details = response.usage.model_dump().get("output_tokens_details") or {}
        return LLMResponse(
            message=text_response,
            tokens_used=response.usage.input_tokens + response.usage.output_tokens,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            _original_response=response,
            reasoning_tokens=output_details.get("thinking_tokens") or 0,
        )

    ## public interface

    async def count_tokens(self, model: str, content: LLMInput | list[LLMInput]) -> int:
        """Get the token count for a given message for the current LLM model.

        The synchronous client must be used for token counting.

        Parameters
        ----------
        model : str
            The name of the model to generate a response with.
        content : LLMInput | list[LLMInput]
            The (correctly) formatted content to send to the API.

        Returns
        -------
        int
            The count of tokens in the given message for the current model.

        """
        try:
            response = await self._client.messages.count_tokens(
                model=model,
                messages=self.transform_input_to_payload(model, content),  # type: ignore
            )
        except Exception as exc:
            error_message = f"Claude API failed to count tokens due to exception: {exc}"
            self.log_exception("%s", error_message)
            raise LLMGenerationFailureError(error_message) from exc

        self.log_debug("Counted Claude input tokens: model=%s tokens=%d", model, response.input_tokens)
        return response.input_tokens

    async def generate_response(
        self,
        model: str,
        content: LLMInput | list[LLMInput],
        system_prompt: str | None = None,
    ) -> LLMResponse:
        """Send a request to the API client.

        Parameters
        ----------
        model : str
            The name of the model to generate a response with.
        content : LLMInput | list[LLMInput]
            The (correctly) formatted content to send to the API.
        system_prompt : str
            The system prompt to use to generate the response with.
        inject_prompt : str | None
            Additional prompt to inject at the start of the system prompt. Usefull
            for custom chats and etc.

        Returns
        -------
        LLMResponse
            The response from the LLM.

        """
        text_generation_response = await self._send_request(
            model, self.transform_input_to_payload(model, content), system_prompt
        )

        return text_generation_response
