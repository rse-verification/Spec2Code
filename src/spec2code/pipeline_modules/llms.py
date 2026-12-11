from __future__ import annotations

"""LLM provider registry and adapter layer used by the pipeline.

This module intentionally provides a small common surface (`model.prompt(...)`) so
the rest of the pipeline can stay provider-agnostic.
"""

import json
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple
from urllib.parse import urlparse

import boto3
import llm
import yaml
from dotenv import load_dotenv
from mako.template import Template
from openai import OpenAI

load_dotenv()

_PARAMETER_REJECTION_TERMS = (
    "deprecated",
    "unsupported",
    "not supported",
    "does not support",
    "only the default",
)


# Prompt templating helper used by prompt assembly.
def conditional_render(prompt: str, context: Dict[str, Any]):
    return Template(prompt).render(**context)


def parse_markdown_backticks(s: str, gemini_output: bool = False) -> str:
    # `gemini_output` is kept for backward compatibility with existing callers.
    _ = gemini_output
    if "```" not in s:
        return s.strip()
    s = s.split("```", 1)[-1].split("\n", 1)[-1]
    s = s.rsplit("```", 1)[0]
    return s.strip()


def prompt(model: Any, prompt_str: str) -> str:
    return model.prompt(prompt_str, stream=False).text()


def prompt_with_temp(model: Any, prompt_str: str, temperature: float = 0.7) -> str:
    model_id = getattr(model, "model_id", "")
    if "o1" in model_id or "gemini" in model_id:
        # Preserve previous behavior for these model families.
        return model.prompt(prompt_str, stream=False).text()
    return model.prompt(prompt_str, stream=False, temperature=temperature).text()


def get_model_name(model: Any) -> str:
    return getattr(model, "model_id", "unknown")


def _env(key: str, default: Optional[str] = None) -> Optional[str]:
    v = os.getenv(key)
    return v if v else default


def ollama_base_url(value: Optional[str] = None) -> str:
    base = (value or _env("OLLAMA_BASE_URL") or "http://localhost:11434/v1").rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


def generation_model_unavailable_reason(provider: str, model_id: str) -> Optional[str]:
    """Filter known non-generation endpoints without an allowlist of model versions.

    Listing a model is not an inference/access test. Unknown text model IDs remain
    usable, including private deployments and fine-tuned models.
    """
    name = model_id.lower()
    if re.search(r"embed|rerank|moderation|whisper|dall-e|\btts\b|transcrib|realtime|(?:^|[./:-])sora|(?:^|[./:-])stable-diffusion", name):
        return "Not a text/code generation model."
    if re.search(r"(?:^|[./:-])(?:image|audio)(?:[./:-]|$)|nova-(?:canvas|reel|sonic)", name):
        return "Image/audio/video generation is not supported by the code pipeline."
    if provider == "openai" and (name in {"babbage-002", "davinci-002"} or "-instruct" in name or name.startswith("text-davinci")):
        return "Legacy completions-only model; the pipeline uses chat or Responses."
    if provider == "openai" and any(part in name for part in ("deep-research", "computer-use")):
        return "Requires a specialized tool workflow rather than standalone code generation."
    return None


def _rejects_parameter(exc: Exception, parameter: str) -> bool:
    """Retry only an explicit parameter-compatibility rejection, never auth/quota errors."""
    if getattr(exc, "status_code", None) not in {400, 422}:
        return False
    message = str(exc).lower()
    return parameter.lower() in message and any(term in message for term in _PARAMETER_REJECTION_TERMS)


def _request_with_optional_temperature(create: Any, kwargs: Dict[str, Any]) -> Any:
    try:
        return create(**kwargs)
    except Exception as exc:
        if "temperature" not in kwargs or not _rejects_parameter(exc, "temperature"):
            raise
        without_temperature = {key: value for key, value in kwargs.items() if key != "temperature"}
        return create(**without_temperature)


def _bedrock_error(exc: Exception) -> Mapping[str, Any]:
    # Transport and credential errors may carry no parsed AWS response.
    response = getattr(exc, "response", None)
    error = response.get("Error") if isinstance(response, Mapping) else None
    return error if isinstance(error, Mapping) else {}


def _bedrock_rejects_parameter(exc: Exception, parameter: str) -> bool:
    """Recognize only Bedrock validation errors about an inference field."""
    error = _bedrock_error(exc)
    if error.get("Code") != "ValidationException":
        return False
    message = str(error.get("Message") or exc).lower()
    return parameter.lower() in message and any(term in message for term in _PARAMETER_REJECTION_TERMS)


@dataclass
class _SimpleLLMResponse:
    # Minimal response shape expected by downstream extraction code.
    _text: str
    _raw: Optional[Dict[str, Any]] = None
    _duration_ms: Optional[float] = None

    def text(self) -> str:
        return self._text

    def json(self) -> Dict[str, Any]:
        return self._raw or {}

    def duration_ms(self) -> float:
        return float(self._duration_ms or 0.0)


class Provider(Protocol):
    def generate(
        self,
        *,
        model_id: str,
        prompt: str,
        temperature: float,
        max_tokens: Optional[int] = None,
        max_completion_tokens: Optional[int] = None,
    ) -> _SimpleLLMResponse: ...


class BedrockProvider:
    # Optional provider kept for teams that still want AWS Bedrock.
    def __init__(self, *, region: Optional[str] = None, profile: Optional[str] = None):
        region_name = region or _env("AWS_REGION") or _env("AWS_DEFAULT_REGION") or "eu-west-1"
        session_kwargs: Dict[str, Any] = {"region_name": region_name}
        if profile:
            session_kwargs["profile_name"] = profile
        session = boto3.Session(**session_kwargs)
        self._client = session.client("bedrock-runtime")
        self._unsupported_inference_fields: Dict[str, set[str]] = {}

    def generate(
        self,
        *,
        model_id: str,
        prompt: str,
        temperature: float,
        max_tokens: Optional[int] = None,
        max_completion_tokens: Optional[int] = None,
    ) -> _SimpleLLMResponse:
        started = time.perf_counter()
        # Prefer Converse API because it is model-family agnostic across Bedrock
        # providers (Anthropic, Nova, etc.) and avoids provider-specific payload
        # shape issues on InvokeModel.
        messages = [{"role": "user", "content": [{"text": prompt}]}]
        unsupported_by_model = getattr(self, "_unsupported_inference_fields", None)
        if unsupported_by_model is None:
            unsupported_by_model = {}
            self._unsupported_inference_fields = unsupported_by_model
        unsupported_fields = unsupported_by_model.setdefault(model_id, set())
        inference_cfg: Dict[str, Any] = {"maxTokens": int(max_tokens or 4096)}
        if "temperature" not in unsupported_fields:
            inference_cfg["temperature"] = float(temperature)

        try:
            try:
                resp = self._client.converse(modelId=model_id, messages=messages, inferenceConfig=inference_cfg)
            except Exception as exc:
                if "temperature" not in inference_cfg or not _bedrock_rejects_parameter(exc, "temperature"):
                    raise
                unsupported_fields.add("temperature")
                resp = self._client.converse(
                    modelId=model_id, messages=messages,
                    inferenceConfig={key: value for key, value in inference_cfg.items() if key != "temperature"},
                )
            data = resp
            parts: List[str] = []
            content_items = (
                ((resp.get("output") or {}).get("message") or {}).get("content")
                or []
            )
            for item in content_items:
                if isinstance(item, dict) and "text" in item:
                    parts.append(str(item.get("text", "")))
        except Exception as converse_exc:
            error = _bedrock_error(converse_exc)
            # Authentication, throttling and inference-profile errors must not be
            # retried with an unrelated native payload (which hides the real error).
            unsupported_api = error.get("Code") in {"UnknownOperationException", "NotImplementedException"} or (
                error.get("Code") == "ValidationException" and "converse" in str(converse_exc).lower()
                and "not support" in str(converse_exc).lower()
            )
            if not unsupported_api:
                raise
            is_anthropic = "anthropic" in str(model_id).lower()
            if not is_anthropic:
                raise RuntimeError(
                    "Bedrock converse call failed for non-Anthropic model/profile. "
                    "Fallback to Anthropic InvokeModel payload is unsafe for this model family. "
                    f"model_id={model_id}; error={converse_exc}"
                ) from converse_exc
            # Fallback for older/runtime-specific setups expecting InvokeModel with
            # Anthropic-style payload.
            body = {
                "anthropic_version": "bedrock-2023-05-31",
                "max_tokens": int(max_tokens or 4096),
                "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}],
            }
            if "temperature" not in unsupported_fields:
                body["temperature"] = float(temperature)

            resp = self._client.invoke_model(
                modelId=model_id,
                body=json.dumps(body).encode("utf-8"),
                accept="application/json",
                contentType="application/json",
            )
            data = json.loads(resp["body"].read())
            parts = []
            for item in (data.get("content", []) or []):
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text", "")))

        return _SimpleLLMResponse(
            _text="".join(parts).strip(),
            _raw={"provider": "bedrock", "model": model_id, "response": data},
            _duration_ms=(time.perf_counter() - started) * 1000.0,
        )


class OpenAICompatibleProvider:
    # Works for OpenAI itself and any endpoint implementing compatible chat APIs.
    def __init__(self, *, base_url: str, api_key: str, protocol: Optional[Dict[str, Any]] = None):
        self._protocol = protocol or {}
        transport = {"timeout": self._protocol["timeout"], "max_retries": 0} if protocol else {}
        self._client = OpenAI(base_url=base_url, api_key=api_key, **transport)
        self._official_openai = urlparse(base_url).hostname == "api.openai.com"

    def generate(
        self,
        *,
        model_id: str,
        prompt: str,
        temperature: float,
        max_tokens: Optional[int] = None,
        max_completion_tokens: Optional[int] = None,
    ) -> _SimpleLLMResponse:
        started = time.perf_counter()
        official = getattr(self, "_official_openai", False)
        protocol = getattr(self, "_protocol", {})
        reasoning = official and bool(re.match(r"^(?:o[134](?:-|$)|gpt-[56](?:[.-]|$))", model_id))
        # Codex and pro variants require Responses rather than Chat Completions.
        responses_only = official and ("codex" in model_id or bool(re.match(r"^(?:o\d|gpt-5).*?-pro(?:-|$)", model_id)))
        if protocol:
            responses_only = protocol.get("api") == "responses"
        omit_temperature = protocol.get("omit_temperature", reasoning)
        parameters = protocol.get("parameters", {})
        if responses_only:
            kwargs = {"model": model_id, "input": prompt}
            limit = max_completion_tokens if max_completion_tokens is not None else max_tokens
            if limit is not None:
                kwargs["max_output_tokens"] = int(limit)
            if not omit_temperature:
                kwargs["temperature"] = float(temperature)
            kwargs.update(parameters)
            response = self._client.responses.create(**kwargs) if protocol else _request_with_optional_temperature(self._client.responses.create, kwargs)
            return _SimpleLLMResponse(
                _text=str(response.output_text or "").strip(),
                _raw={"provider": "openai-compatible", "model": model_id, "response": response.model_dump(),
                      "request_parameters": {key: value for key, value in kwargs.items() if key != "input"}},
                _duration_ms=(time.perf_counter() - started) * 1000.0,
            )
        kwargs: Dict[str, Any] = {
            "model": model_id,
            "messages": [{"role": "user", "content": prompt}],
        }
        if not omit_temperature:
            kwargs["temperature"] = float(temperature)
        if max_completion_tokens is not None:
            kwargs["max_completion_tokens"] = int(max_completion_tokens)
        elif max_tokens is not None:
            kwargs["max_completion_tokens" if reasoning else "max_tokens"] = int(max_tokens)

        # Compatible servers differ on token-limit names. Only retry explicit
        # unsupported-parameter errors, and only once per parameter.
        kwargs.update(parameters)
        changed: set[str] = set()
        for _ in range(1 if protocol else 3):
            try:
                resp = self._client.chat.completions.create(**kwargs)
                break
            except Exception as exc:
                if protocol:
                    raise
                if "temperature" in kwargs and _rejects_parameter(exc, "temperature"):
                    kwargs.pop("temperature")
                    continue
                token_key = "max_completion_tokens" if "max_completion_tokens" in kwargs else "max_tokens"
                if token_key in kwargs and "tokens" not in changed and _rejects_parameter(exc, token_key):
                    other_key = "max_tokens" if token_key == "max_completion_tokens" else "max_completion_tokens"
                    kwargs[other_key] = kwargs.pop(token_key)
                    changed.add("tokens")
                    continue
                raise
        else:
            raise RuntimeError(f"Model '{model_id}' rejected the supported generation parameters.")
        text = ""
        if resp.choices and resp.choices[0].message:
            text = resp.choices[0].message.content or ""

        raw = resp.model_dump()
        return _SimpleLLMResponse(
            _text=text.strip(),
            _raw={"provider": "openai-compatible", "model": model_id, "response": raw,
                  "request_parameters": {key: value for key, value in kwargs.items() if key != "messages"}},
            _duration_ms=(time.perf_counter() - started) * 1000.0,
        )


class AnthropicProvider:
    def __init__(self, *, api_key: str, protocol: Optional[Dict[str, Any]] = None):
        from anthropic import Anthropic

        self._protocol = protocol or {}
        transport = {"timeout": self._protocol["timeout"], "max_retries": 0} if protocol else {}
        self._client = Anthropic(api_key=api_key, **transport)

    def generate(
        self,
        *,
        model_id: str,
        prompt: str,
        temperature: float,
        max_tokens: Optional[int] = None,
        max_completion_tokens: Optional[int] = None,
    ) -> _SimpleLLMResponse:
        started = time.perf_counter()
        protocol = getattr(self, "_protocol", {})
        kwargs = {
            "model": model_id,
            "max_tokens": int(max_tokens or max_completion_tokens or 4096),
            "messages": [{"role": "user", "content": prompt}],
            **protocol.get("parameters", {}),
        }
        if not protocol.get("omit_temperature"):
            kwargs["temperature"] = float(temperature)
        response = self._client.messages.create(**kwargs) if protocol else _request_with_optional_temperature(self._client.messages.create, kwargs)
        text = "".join(
            str(item.text)
            for item in response.content
            if getattr(item, "type", None) == "text"
        )
        return _SimpleLLMResponse(
            _text=text.strip(),
            _raw={"provider": "anthropic", "model": model_id, "response": response.model_dump(),
                  **({"request_parameters": {key: value for key, value in kwargs.items() if key != "messages"}} if protocol else {})},
            _duration_ms=(time.perf_counter() - started) * 1000.0,
        )


class OllamaProvider(OpenAICompatibleProvider):
    # Ollama exposes an OpenAI-compatible API under /v1.
    def __init__(self, *, base_url: Optional[str] = None, api_key: Optional[str] = None):
        ollama_base = ollama_base_url(base_url)
        ollama_key = api_key or _env("OLLAMA_API_KEY", "ollama") or "ollama"
        super().__init__(base_url=str(ollama_base), api_key=str(ollama_key))


class ModelHandle:
    # Adapter that normalizes all providers to the pipeline's `model.prompt(...)` contract.
    def __init__(
        self,
        *,
        name: str,
        model_id: str,
        provider: Provider,
        default_temperature: float = 0.7,
        default_max_tokens: Optional[int] = None,
        default_max_completion_tokens: Optional[int] = None,
    ):
        self.name = name
        self.model_id = model_id
        self._provider = provider
        self._default_temperature = float(default_temperature)
        self._default_max_tokens = default_max_tokens
        self._default_max_completion_tokens = default_max_completion_tokens

    def prompt(
        self,
        prompt: str,
        stream: bool = False,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        max_completion_tokens: Optional[int] = None,
    ) -> _SimpleLLMResponse:
        if stream:
            raise NotImplementedError("Streaming not implemented.")
        effective_max_tokens = max_tokens
        effective_max_completion_tokens = max_completion_tokens
        if effective_max_tokens is None and effective_max_completion_tokens is None:
            effective_max_tokens = self._default_max_tokens
            effective_max_completion_tokens = self._default_max_completion_tokens
        return self._provider.generate(
            model_id=self.model_id,
            prompt=prompt,
            temperature=float(temperature if temperature is not None else self._default_temperature),
            max_tokens=effective_max_tokens,
            max_completion_tokens=effective_max_completion_tokens,
        )


ModelSpec = Dict[str, Any]


_DEFAULT_YAML_PATH = Path(__file__).resolve().parents[3] / "config" / "llm_providers.yaml"


def _load_yaml_model_config() -> tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    cfg_override = _env("SPEC2CODE_LLM_CONFIG")
    cfg_path = Path(cfg_override if cfg_override else str(_DEFAULT_YAML_PATH))
    if not cfg_path.is_file():
        return {}, {}

    with cfg_path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    providers = data.get("providers", {}) or {}
    models = data.get("models", {}) or {}
    if not isinstance(providers, dict) or not isinstance(models, dict):
        raise ValueError("Invalid LLM YAML config: expected top-level 'providers' and 'models' mappings.")

    return providers, models


def _available_specs() -> tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    providers, yaml_models = _load_yaml_model_config()
    for model_name, spec in yaml_models.items():
        if not isinstance(spec, dict):
            raise ValueError(f"Model '{model_name}' in YAML config must be a mapping.")
    return providers, {name: dict(spec) for name, spec in yaml_models.items()}


def available_model_names() -> List[str]:
    _, merged_models = _available_specs()
    return sorted(merged_models.keys())


def available_provider_specs() -> tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    providers, models = _available_specs()
    return (
        {name: dict(spec) for name, spec in providers.items()},
        {name: dict(spec) for name, spec in models.items()},
    )


def _build_provider(provider_spec: Dict[str, Any]) -> Provider:
    provider_type = str(provider_spec.get("type", "")).strip()
    protocol = {"protocol": provider_spec["protocol"]} if "protocol" in provider_spec else {}
    if provider_type == "anthropic":
        key_env = str(provider_spec.get("api_key_env", "ANTHROPIC_API_KEY"))
        api_key = _env(key_env)
        if not api_key:
            raise RuntimeError(f"Missing environment variable: {key_env}")
        return AnthropicProvider(api_key=api_key, **protocol)
    if provider_type == "bedrock":
        region = provider_spec.get("region") or _env(str(provider_spec.get("region_env", "AWS_REGION")))
        profile = provider_spec.get("profile")
        if not profile and provider_spec.get("profile_env"):
            profile = _env(str(provider_spec["profile_env"]))
        return BedrockProvider(region=region, profile=profile)

    if provider_type == "openai-compatible":
        base_url_env = provider_spec.get("base_url_env")
        base_url = _env(str(base_url_env)) if base_url_env else None
        if not base_url:
            base_url = provider_spec.get("base_url")
        if not base_url:
            raise RuntimeError("openai-compatible provider requires base_url (or base_url_env).")

        api_key_env = provider_spec.get("api_key_env")
        api_key = _env(str(api_key_env)) if api_key_env else None
        if not api_key:
            api_key = provider_spec.get("api_key")
        if not api_key and not protocol:
            api_key = _env("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("openai-compatible provider requires api_key (or api_key_env/OPENAI_API_KEY).")
        return OpenAICompatibleProvider(base_url=str(base_url), api_key=str(api_key), **protocol)

    if provider_type == "ollama":
        base_url_env = provider_spec.get("base_url_env")
        base_url = _env(str(base_url_env)) if base_url_env else None
        if not base_url:
            base_url = provider_spec.get("base_url")
        api_key_env = provider_spec.get("api_key_env")
        api_key = _env(str(api_key_env)) if api_key_env else None
        if not api_key:
            api_key = provider_spec.get("api_key")
        return OllamaProvider(base_url=str(base_url) if base_url else None, api_key=str(api_key) if api_key else None)

    raise ValueError(f"Unknown provider type: {provider_type}")


def build_model(name: str) -> Any:
    providers, specs = _available_specs()
    provider_prefix, separator, model_id = name.partition("/")
    if name not in specs and separator and provider_prefix in {"openai", "openrouter", "ollama", "vllm", "anthropic"}:
        if not model_id:
            raise KeyError(f"Invalid model name '{name}' (missing model id).")
        reason = generation_model_unavailable_reason(provider_prefix, model_id)
        if reason:
            raise ValueError(f"Cannot generate code with '{name}': {reason}")
        if provider_prefix == "anthropic":
            api_key = _env("ANTHROPIC_API_KEY")
            if not api_key:
                raise RuntimeError("Missing environment variable: ANTHROPIC_API_KEY")
            provider: Provider = AnthropicProvider(api_key=api_key)
        elif provider_prefix == "ollama":
            provider = OllamaProvider()
        else:
            env_prefix = {"openai": "OPENAI", "openrouter": "OPENROUTER", "vllm": "VLLM"}[provider_prefix]
            base_url = _env(f"{env_prefix}_BASE_URL") or (
                {"openai": "https://api.openai.com/v1", "openrouter": "https://openrouter.ai/api/v1", "vllm": "http://localhost:8000/v1"}[provider_prefix]
            )
            api_key = _env(f"{env_prefix}_API_KEY") or ("not-required" if provider_prefix == "vllm" else None)
            if not api_key:
                raise RuntimeError(f"Missing environment variable: {env_prefix}_API_KEY")
            provider = OpenAICompatibleProvider(base_url=base_url, api_key=api_key)
        if provider_prefix == "openai":
            return ModelHandle(
                name=name,
                model_id=model_id,
                provider=provider,
                default_max_completion_tokens=4096,
            )
        return ModelHandle(name=name, model_id=model_id, provider=provider, default_max_tokens=4096)

    if name.startswith("bedrock-profile/"):
        model_id = name.split("/", 1)[1].strip()
        if not model_id:
            raise KeyError("Invalid model name 'bedrock-profile/' (missing profile id/arn).")
        provider = BedrockProvider(
            region=_env("AWS_REGION") or _env("AWS_DEFAULT_REGION") or "eu-west-1",
            profile=_env("AWS_PROFILE"),
        )
        return ModelHandle(
            name=name,
            model_id=model_id,
            provider=provider,
            default_max_tokens=4096,
        )

    if name.startswith("bedrock/"):
        model_id = name.split("/", 1)[1].strip()
        if not model_id:
            raise KeyError("Invalid model name 'bedrock/' (missing model id).")
        provider = BedrockProvider(
            region=_env("AWS_REGION") or _env("AWS_DEFAULT_REGION") or "eu-west-1",
            profile=_env("AWS_PROFILE"),
        )
        return ModelHandle(
            name=name,
            model_id=model_id,
            provider=provider,
            default_max_tokens=4096,
        )

    if name.startswith("bedrock:"):
        model_id = name.split(":", 1)[1].strip()
        if not model_id:
            raise KeyError("Invalid model name 'bedrock:' (missing model id).")
        provider = BedrockProvider(
            region=_env("AWS_REGION") or _env("AWS_DEFAULT_REGION") or "eu-west-1",
            profile=_env("AWS_PROFILE"),
        )
        return ModelHandle(
            name=name,
            model_id=model_id,
            provider=provider,
            default_max_tokens=4096,
        )

    if name not in specs:
        raise KeyError(f"Unknown model name '{name}'. Available: {sorted(specs.keys())}")

    spec = specs[name]
    if "provider" in spec:
        provider_name = str(spec["provider"])
        provider_spec = providers.get(provider_name)
        if not isinstance(provider_spec, dict):
            raise RuntimeError(f"Model '{name}' references unknown provider '{provider_name}'.")
        provider = _build_provider({**provider_spec, "protocol": spec["protocol"]} if "protocol" in spec else provider_spec)
        model_id = str(spec.get("model") or spec.get("id") or "")
        if not model_id:
            raise RuntimeError(f"Model '{name}' must define 'model' (or 'id') in YAML config.")
        return ModelHandle(
            name=name,
            model_id=model_id,
            provider=provider,
            default_temperature=float(spec.get("default_temperature", 0.7)),
            default_max_tokens=int(spec["max_tokens"]) if spec.get("max_tokens") is not None else None,
            default_max_completion_tokens=(
                int(spec["max_completion_tokens"])
                if spec.get("max_completion_tokens") is not None
                else None
            ),
        )

    model_type = spec.get("type", "llm")
    model_id = spec["id"]
    if model_type == "llm":
        model: llm.Model = llm.get_model(model_id)
        key_env = spec.get("key_env")
        if key_env:
            key = _env(str(key_env))
            if not key:
                raise RuntimeError(f"Missing environment variable: {key_env}")
            model.key = key
        return model

    if model_type == "bedrock":
        provider = BedrockProvider(
            region=_env(spec.get("region_env", "AWS_REGION")) or _env("AWS_DEFAULT_REGION") or "eu-west-1",
            profile=_env(spec.get("profile_env", "AWS_PROFILE")),
        )
        return ModelHandle(
            name=name,
            model_id=model_id,
            provider=provider,
            default_max_tokens=int(spec.get("max_tokens", 4096)),
        )

    raise ValueError(f"Unknown model type: {model_type}")


def build_models(names: Sequence[str]) -> Dict[str, Any]:
    return {n: build_model(n) for n in names}


def parse_dual_artifact(raw: str) -> Tuple[str, Optional[str], Dict[str, Any]]:
    s = raw.strip()

    try:
        obj = json.loads(s)
        if isinstance(obj, dict) and "c" in obj and "h" in obj:
            c = obj["c"]
            h = obj["h"]
            if isinstance(c, str) and isinstance(h, str):
                return c.strip(), h.strip(), {"format": "json"}
    except json.JSONDecodeError:
        pass

    c_only = parse_markdown_backticks(s)
    return c_only, None, {"format": "fallback"}
