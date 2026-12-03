"""LLM 호출을 한 곳에서 해요. 키가 없거나 실패하면 None을 돌려줘요."""

import logging
from typing import TypeVar

from openai import OpenAI, OpenAIError
from pydantic import BaseModel, ValidationError

from app.core.config import get_settings

T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger(__name__)


def ask_json(instructions: str, data: str, schema: type[T]) -> T | None:
    settings = get_settings()

    key = settings.llm_api_key.get_secret_value()

    if not key or not settings.llm_model:
        return None

    try:
        client = OpenAI(api_key=key, timeout=settings.llm_timeout_seconds, max_retries=1)

        response = client.responses.parse(
            model=settings.llm_model,
            instructions=instructions,
            input=data,
            text_format=schema,
            max_output_tokens=1000,
        )
        return response.output_parsed

    except (OpenAIError, ValidationError) as exc:
        logger.warning("LLM 호출 실패: %s", type(exc).__name__)
        return None
