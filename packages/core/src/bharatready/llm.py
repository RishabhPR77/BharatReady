"""Talks to AI models with the user's own key.

Model names are never trusted from this file alone. Providers retire models often, so the
picker asks the provider which models this key can use, and only shows those.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import typer
from pydantic import BaseModel, ValidationError

M = TypeVar("M", bound=BaseModel)


class AiError(Exception):
    """A problem with the provider, in words for the user. Never contains the key."""


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    key_env: str
    key_page: str
    # Shown first when the provider still offers them. The first one is the recommendation.
    suggested: tuple[str, ...]
    note: str = ""
    # Models the provider has announced it will switch off, or already redirects elsewhere.
    leaving: str = r"(?!)"
    json_schema: bool = True
    needs_key: bool = True
    # Where to ask about the key itself, when the list of models is open to everyone.
    key_check: str = ""


# Checked against each provider's own documentation on 25 December 2026.
PROVIDERS = {
    p.id: p
    for p in (
        Provider(
            "gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/",
            "GEMINI_API_KEY", "https://aistudio.google.com/apikey",
            ("gemini-helium", "gemini-4-neon", "gemini-4-carbon"),
            "free tier for gemini-helium",
            r"gemini-(1|2)\.|gemini-4-argon|gemini-3\.(5|7)-flash$|gemini-3\.1-flash-lite"
            r"|gemini-3-(pro|flash)-preview",
        ),
        Provider(
            "anthropic", "Anthropic Claude", "https://api.anthropic.com",
            "ANTHROPIC_API_KEY", "https://platform.claude.com/settings/keys",
            ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"),
            "", r"claude-(3|opus-4-(0|1|2|5)|sonnet-4-(0|2|5)|mythos-preview)",
        ),
        Provider(
            "openai", "OpenAI", "https://api.openai.com/v1",
            "OPENAI_API_KEY", "https://platform.openai.com/api-keys",
            ("gpt-6.2-sol", "gpt-6.3-astra", "gpt-6-luna"),
            "", r"gpt-3|gpt-4|gpt-5($|-)|gpt-5\.1|gpt-5\.3-codex|gpt-5\.4-nano|o\d|chatgpt",
        ),
        Provider(
            "xai", "xAI Grok", "https://api.grok.com/v1",
            "XAI_API_KEY", "https://console.x.ai",
            ("grok-4.7", "grok-4.3"),
        ),
        Provider(
            "openrouter", "OpenRouter", "https://openrouter.ai/api/v1",
            "OPENROUTER_API_KEY", "https://openrouter.ai/settings/keys",
            ("google/gemini-helium", "anthropic/claude-opus-5.6", "openai/gpt-6.2-sol",
             "google/gemma-4-31b-it:free"),
            "one key for many companies' models, some free", key_check="/key",
        ),
        Provider(
            "groq", "Groq", "https://api.groq.com/openai/v1",
            "GROQ_API_KEY", "https://console.groq.com/keys",
            ("openai/gpt-oss-120b", "openai/gpt-oss-20b"),
            "a different company from xAI's Grok",
        ),
        Provider(
            "mistral", "Mistral", "https://api.mistral.ai/v1",
            "MISTRAL_API_KEY", "https://console.mistral.ai/api-keys",
            ("mistral-large-latest", "mistral-5-flash"),
        ),
        Provider(
            "deepseek", "DeepSeek", "https://api.deepseek.com",
            "DEEPSEEK_API_KEY", "https://platform.deepseek.com/api_keys",
            ("deepseek-v4-pro", "deepseek-flash"),
            # These names still work but are served by another model.
            leaving=r"deepseek-v4-flash", json_schema=False,
        ),
        Provider(
            "sarvam", "Sarvam AI", "https://api.sarvam.ai/v2",
            "SARVAM_API_KEY", "https://dashboard.sarvam.ai",
            ("sarvam-105b", "gemma4"),
            "made in India for Indian languages",
        ),
        Provider(
            "cerebras", "Cerebras", "https://api.cerebras.ai/v1",
            "CEREBRAS_API_KEY", "https://cloud.cerebras.ai",
            ("gpt-oss-120b", "qwen-3.8-27b"),
        ),
        Provider(
            "ollama", "Ollama", "http://localhost:11434/v1",
            "OLLAMA_API_KEY", "https://ollama.com/download", (),
            "runs on this computer: free, private, no key", needs_key=False,
        ),
    )
}  # fmt: skip

# Models that do not hold a written conversation.
_OTHER_USES = re.compile(
    r"audio|realtime|image|imagine|video|tts|speech|transcribe|translate|whisper|voxtral|embed"
    r"|moderation|guard|safety|safeguard|ocr|live|sora|dall-e|veo|lyria|codex|cyber|rosalind"
    r"|davinci|babbage|robotics|computer-use|nano-banana|orpheus|deep-research"
    r"|:batch|:tee|multi-agent|aqa",
    re.IGNORECASE,
)


def usable(provider: Provider, raw: dict[str, Any]) -> str | None:
    """The model's name, if it can answer questions and is not being switched off."""
    name = str(raw.get("id", "")).removeprefix("models/")
    if not name or _OTHER_USES.search(name) or re.match(provider.leaving, name):
        return None
    if raw.get("deprecation") or raw.get("expiration_date"):
        return None
    if (
        raw.get("type") not in (None, "chat", "model", "base", "fine-tuned")
        or raw.get("access") == "provisioned"
    ):
        return None
    outputs = (raw.get("architecture") or {}).get("output_modalities")
    if outputs and "text" not in outputs:
        return None
    abilities = raw.get("capabilities")
    if isinstance(abilities, dict) and abilities.get("completion_chat") is False:
        return None
    return name


def _explain(error: Exception, provider: Provider, model: str, key: str | None) -> AiError:
    status = getattr(error, "status_code", None)
    # The SDKs leave out the message when a provider words its errors in its own way.
    body = getattr(getattr(error, "response", None), "text", "") or str(error)
    said = " ".join(body.split())[:300]
    if key:
        said = said.replace(key, "[key]")
    if status in (401, 403) or (status == 400 and re.search(r"api.?key", said, re.I)):
        return AiError(f"{provider.name} did not accept the key. Check it at {provider.key_page}")
    if status == 402:
        return AiError(f"The {provider.name} account has no credit left.")
    if status == 404:
        return AiError(
            f'{provider.name} does not offer "{model}" to this key. '
            "Pick another one with: bharatready ai setup"
        )
    if status == 429:
        return AiError(f"{provider.name} says the limit for this key or model is used up for now.")
    if status is None:
        if provider.id == "ollama":
            return AiError("Ollama is not running on this computer. Start it and try again.")
        return AiError(f"Could not reach {provider.name}. Check the internet connection.")
    return AiError(f"{provider.name} returned an error ({status}): {said}")


@dataclass
class Llm:
    provider: Provider
    model: str = ""
    key: str | None = field(default=None, repr=False)
    # Each request can cost the user money, so there is always a limit.
    limit: int = 20
    used: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    # How strictly to ask for JSON. Lowered when a model does not support it.
    _formats: list[str] = field(default_factory=list)
    _client: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self._formats = ["json_schema", "json_object", "text"]
        if not self.provider.json_schema:
            self._formats.pop(0)
        try:
            if self.provider.id == "anthropic":
                from anthropic import Anthropic

                # Without a key, the SDK uses the sign-in made by "ant auth login".
                self._client = Anthropic(
                    api_key=self.key, base_url=self.provider.base_url, timeout=120
                )
            else:
                from openai import OpenAI

                self._client = OpenAI(
                    api_key=self.key or "none", base_url=self.provider.base_url, timeout=120
                )
        except ImportError as error:
            raise AiError("AI features need extra packages. Install bharatready[ai].") from error
        except Exception as error:
            raise self._error(error) from None

    @property
    def label(self) -> str:
        return f"{self.provider.name}, {self.model}"

    def _error(self, error: Exception) -> AiError:
        # "from None" where this is raised keeps the request, and so the key, out of tracebacks.
        return _explain(error, self.provider, self.model, self.key)

    def models(self) -> list[str]:
        """What this key can use right now: suggestions first, then the rest by name."""
        try:
            if self.provider.key_check:
                self._client.get(self.provider.key_check, cast_to=object)
            raw = [m.to_dict() for m in self._client.models.list()]
        except Exception as error:
            raise self._error(error) from None
        names = {name for m in raw if (name := usable(self.provider, m))}
        first = [s for s in self.provider.suggested if s in names]
        return first + sorted(names - set(first))

    def ask(self, system: str, data: object, answer: type[M]) -> M:
        """Send data and get back an object of the given shape, or raise AiError."""
        for _ in range(2):
            with self._lock:
                if self.used >= self.limit:
                    raise AiError(f"Stopped at the limit of {self.limit} AI requests.")
                self.used += 1
            try:
                return self._send(system, json.dumps(data, ensure_ascii=False), answer)
            except ValidationError:
                continue  # Not the shape we asked for. One more try.
        raise AiError(f"{self.model} did not answer in a usable form.")

    def _send(self, system: str, content: str, answer: type[M]) -> M:
        try:
            if self.provider.id == "anthropic":
                reply = self._client.messages.parse(
                    model=self.model, max_tokens=16_000, system=system,
                    messages=[{"role": "user", "content": content}], output_format=answer,
                )  # fmt: skip
                # A refusal or a cut-off answer has nothing usable in it.
                if reply.stop_reason != "end_turn" or reply.parsed_output is None:
                    raise AiError(f"{self.model} gave no answer ({reply.stop_reason}).")
                return answer.model_validate(reply.parsed_output.model_dump())
            return answer.model_validate_json(_json_part(self._chat(system, content, answer)))
        except (AiError, ValidationError):
            raise
        except Exception as error:
            raise self._error(error) from None

    def _chat(self, system: str, content: str, answer: type[BaseModel]) -> str:
        schema = answer.model_json_schema()
        system += "\n\nAnswer only with JSON that fits this schema:\n" + json.dumps(schema)
        shapes: dict[str, dict[str, Any]] = {
            "json_schema": {"response_format": {"type": "json_schema", "json_schema": {
                "name": "answer", "strict": True, "schema": schema}}},
            "json_object": {"response_format": {"type": "json_object"}},
            "text": {},
        }  # fmt: skip
        while True:
            chosen = self._formats[0]
            try:
                reply = self._client.chat.completions.create(
                    model=self.model, **shapes[chosen],
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": content}],
                )  # fmt: skip
                return (reply.choices[0].message.content or "") if reply.choices else ""
            except Exception as error:
                # Many models refuse the strict form, so ask again in a looser one.
                if getattr(error, "status_code", None) not in (400, 422) or chosen == "text":
                    raise
                with self._lock:
                    if self._formats[0] == chosen:
                        self._formats.pop(0)


def _json_part(text: str) -> str:
    """The JSON object in an answer that may also hold thoughts or a code fence."""
    text = re.sub(r"(?s)<think>.*?</think>", "", text)
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if 0 <= start < end else text


# --- What the user chose ---------------------------------------------------------------


class Choice(BaseModel):
    provider: str
    model: str


def _choice_file() -> Path:
    folder = os.environ.get("BHARATREADY_CONFIG_DIR") or typer.get_app_dir("bharatready")
    return Path(folder) / "ai.json"


def save_choice(choice: Choice) -> None:
    path = _choice_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(choice.model_dump_json(), "utf-8")


def load_choice() -> Choice | None:
    try:
        return Choice.model_validate_json(_choice_file().read_text("utf-8"))
    except (OSError, ValidationError):
        return None


def parse_choice(text: str) -> Choice:
    provider, _, model = text.partition(":")
    if provider not in PROVIDERS or not model:
        raise ValueError(f"Write it as PROVIDER:MODEL. Providers: {', '.join(PROVIDERS)}.")
    return Choice(provider=provider, model=model)


def find_key(provider: Provider) -> str | None:
    """From the environment first, then from this computer's password store."""
    for name in ("BHARATREADY_AI_KEY", provider.key_env):
        if value := os.environ.get(name, "").strip():
            return value
    try:
        import keyring

        return keyring.get_password("bharatready", provider.id)
    except Exception:  # No password store on this computer, such as a server.
        return None


def save_key(provider: Provider, key: str) -> bool:
    try:
        import keyring

        keyring.set_password("bharatready", provider.id, key)
        return True
    except Exception:
        return False


def forget_key(provider: Provider) -> bool:
    try:
        import keyring

        keyring.delete_password("bharatready", provider.id)
        return True
    except Exception:
        return False


def connect(choice: Choice, limit: int) -> Llm:
    """Check the key and the model now, so a problem shows before the slow part."""
    provider = PROVIDERS.get(choice.provider)
    if not provider:
        raise AiError(f"Unknown AI provider: {choice.provider}")
    key = find_key(provider)
    # Anthropic also has a sign-in without a key.
    if provider.needs_key and not key and provider.id != "anthropic":
        raise AiError(
            f"There is no {provider.name} key. Run: bharatready ai setup "
            f"(or set {provider.key_env})"
        )
    llm = Llm(provider, choice.model, key, limit)
    offered = llm.models()
    if not any(_same(choice.model, name) for name in offered):
        # Short names may be missing from the list, so only a real refusal counts.
        try_out(llm)
    return llm


def _same(wanted: str, offered: str) -> bool:
    return offered == wanted or offered == f"{wanted}:latest"


class _Hello(BaseModel):
    model_config = {"extra": "forbid"}
    ok: bool


def try_out(llm: Llm) -> None:
    """One very small real request."""
    llm.ask('This is a connection test. Set "ok" to true.', {"test": 1}, _Hello)


def names(items: Iterable[Provider]) -> list[str]:
    return [f"{p.name}{f' ({p.note})' if p.note else ''}" for p in items]
