import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.messages import AIMessage
from langchain_google_genai import ChatGoogleGenerativeAI

GEMINI_MODEL = "gemini-3.5-flash-lite"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def normalize_gemini_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise TypeError("Gemini response content must be text or a list of content blocks.")

    text_parts = []
    for part in content:
        if isinstance(part, str):
            text_parts.append(part)
        elif isinstance(part, dict) and isinstance(part.get("text"), str):
            text_parts.append(part["text"])
        else:
            text = getattr(part, "text", None)
            if not isinstance(text, str):
                raise TypeError("Gemini returned a non-text content block.")
            text_parts.append(text)

    if not text_parts:
        raise ValueError("Gemini returned no text content.")
    return "".join(text_parts)


class GeminiTextAdapter:
    def __init__(self, client: ChatGoogleGenerativeAI) -> None:
        self._client = client

    def invoke(self, prompt: str) -> AIMessage:
        response = self._client.invoke(prompt)
        return AIMessage(content=normalize_gemini_content(response.content))


def install_gemini_provider(agent_module) -> None:
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Set GEMINI_API_KEY in the environment or project .env file.")

    @lru_cache(maxsize=8)
    def get_gemini_llm(model_name: str) -> GeminiTextAdapter:
        client = ChatGoogleGenerativeAI(
            model=model_name,
            api_key=api_key,
        )
        return GeminiTextAdapter(client)

    agent_module.get_llm = get_gemini_llm
