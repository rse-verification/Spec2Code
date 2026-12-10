"""Provider contracts use deterministic SDK doubles, never paid inference."""
import io
import json
import sys
from types import SimpleNamespace

import pytest

from spec2code.pipeline_modules import llms


@pytest.fixture
def empty_registry(monkeypatch):
    monkeypatch.setattr(llms, "_available_specs", lambda: ({}, {}))


def test_model_handle_defaults_overrides_and_stream_rejection():
    calls = []
    response = llms._SimpleLLMResponse("generated", {"usage": 3}, 12.5)
    provider = SimpleNamespace(generate=lambda **kwargs: calls.append(kwargs) or response)
    model = llms.ModelHandle(
        name="alias", model_id="deployment", provider=provider,
        default_temperature=0.2, default_max_completion_tokens=1024,
    )
    assert model.prompt("first", temperature=None) is response
    assert calls[-1] == {
        "model_id": "deployment", "prompt": "first", "temperature": 0.2,
        "max_tokens": None, "max_completion_tokens": 1024,
    }
    model.prompt("override", temperature=0, max_tokens=50)
    assert calls[-1]["temperature"] == 0
    assert calls[-1]["max_tokens"] == 50
    assert calls[-1]["max_completion_tokens"] is None
    model.prompt("completion override", max_completion_tokens=70)
    assert calls[-1]["max_completion_tokens"] == 70
    with pytest.raises(NotImplementedError, match="Streaming"):
        model.prompt("unused", stream=True)
    assert len(calls) == 3
    assert response.text() == "generated"
    assert response.json() == {"usage": 3}
    assert response.duration_ms() == 12.5
    assert llms._SimpleLLMResponse("").duration_ms() == 0
    assert llms._SimpleLLMResponse("").json() == {}


@pytest.mark.parametrize("model_id,with_temperature", [
    ("o1-mini", False), ("gemini-pro", False), ("ordinary", True),
])
def test_prompt_helpers_preserve_legacy_temperature_rules(model_id, with_temperature):
    calls = []
    model = SimpleNamespace(
        model_id=model_id,
        prompt=lambda *args, **kwargs: calls.append((args, kwargs)) or llms._SimpleLLMResponse("ok"),
    )
    assert llms.prompt(model, "plain") == "ok"
    assert calls[-1] == (("plain",), {"stream": False})
    assert llms.prompt_with_temp(model, "custom", 0.1) == "ok"
    expected = {"stream": False, **({"temperature": 0.1} if with_temperature else {})}
    assert calls[-1] == (("custom",), expected)
    assert llms.get_model_name(model) == model_id
    assert llms.get_model_name(object()) == "unknown"


@pytest.mark.parametrize("raw,expected", [
    ('{"c":" int x; ","h":" extern int x; "}', ("int x;", "extern int x;", {"format": "json"})),
    ('{"c":1,"h":"header"}', ('{"c":1,"h":"header"}', None, {"format": "fallback"})),
    ('["not", "artifacts"]', ('["not", "artifacts"]', None, {"format": "fallback"})),
    ("```c\nint x;\n```", ("int x;", None, {"format": "fallback"})),
    (" int x; ", ("int x;", None, {"format": "fallback"})),
])
def test_legacy_dual_artifact_formats(raw, expected):
    assert llms.parse_dual_artifact(raw) == expected


def test_conditional_prompt_template():
    assert llms.conditional_render("${name}: ${count + 1}", {"name": "code", "count": 2}) == "code: 3"


@pytest.mark.parametrize("content", ["providers: [bad]\nmodels: {}", "providers: {}\nmodels: [bad]"])
def test_yaml_rejects_non_mapping_sections(tmp_path, monkeypatch, content):
    path = tmp_path / "providers.yaml"
    path.write_text(content)
    monkeypatch.setenv("SPEC2CODE_LLM_CONFIG", str(path))
    with pytest.raises(ValueError, match="mappings"):
        llms._load_yaml_model_config()


def test_yaml_empty_missing_and_alias_catalog(tmp_path, monkeypatch):
    path = tmp_path / "providers.yaml"
    monkeypatch.setenv("SPEC2CODE_LLM_CONFIG", str(path))
    assert llms._load_yaml_model_config() == ({}, {})
    path.write_text("")
    assert llms._load_yaml_model_config() == ({}, {})
    path.write_text("providers:\n  local:\n    type: ollama\nmodels:\n  z: {provider: local, model: deployment}\n  a: {id: plugin}")
    assert llms.available_model_names() == ["a", "z"]
    providers, models = llms.available_provider_specs()
    providers["local"]["type"] = "changed"
    models["z"]["model"] = "changed"
    assert llms.available_provider_specs()[0]["local"]["type"] == "ollama"
    assert llms.available_provider_specs()[1]["z"]["model"] == "deployment"
    path.write_text("models:\n  broken: not-a-mapping")
    with pytest.raises(ValueError, match="must be a mapping"):
        llms.available_model_names()


@pytest.mark.parametrize("kind", ["bedrock", "openai-compatible", "ollama"])
def test_provider_factory_environment_precedence(monkeypatch, kind):
    calls = []
    cls = {"bedrock": "BedrockProvider", "openai-compatible": "OpenAICompatibleProvider", "ollama": "OllamaProvider"}[kind]
    monkeypatch.setattr(llms, cls, lambda **kwargs: calls.append(kwargs) or "provider")
    monkeypatch.setenv("TEST_REGION", "region-env")
    monkeypatch.setenv("TEST_PROFILE", "profile-env")
    monkeypatch.setenv("TEST_URL", "http://local.test/v1")
    monkeypatch.setenv("TEST_KEY", "fixture-key")
    spec = {
        "type": kind, "region_env": "TEST_REGION", "profile_env": "TEST_PROFILE",
        "base_url_env": "TEST_URL", "api_key_env": "TEST_KEY",
        "base_url": "http://fallback.test", "api_key": "fallback",
    }
    assert llms._build_provider(spec) == "provider"
    expected = (
        {"region": "region-env", "profile": "profile-env"} if kind == "bedrock"
        else {"base_url": "http://local.test/v1", "api_key": "fixture-key"}
    )
    assert calls == [expected]


@pytest.mark.parametrize("spec,message", [
    ({"type": "unknown"}, "Unknown provider type"),
    ({"type": "openai-compatible"}, "requires base_url"),
    ({"type": "openai-compatible", "base_url": "http://local.test"}, "requires api_key"),
])
def test_provider_factory_reports_configuration_errors(spec, message):
    with pytest.raises((ValueError, RuntimeError), match=message):
        llms._build_provider(spec)


def test_provider_factory_static_values_and_optional_ollama_credentials(monkeypatch):
    calls = []
    monkeypatch.setattr(llms, "OpenAICompatibleProvider", lambda **kw: calls.append(kw))
    llms._build_provider({"type": "openai-compatible", "base_url": "http://local.test", "api_key": "fixture"})
    assert calls[-1] == {"base_url": "http://local.test", "api_key": "fixture"}
    monkeypatch.setenv("OPENAI_API_KEY", "environment-fixture")
    llms._build_provider({"type": "openai-compatible", "base_url": "http://local.test"})
    assert calls[-1]["api_key"] == "environment-fixture"
    monkeypatch.setattr(llms, "OllamaProvider", lambda **kw: calls.append(kw))
    llms._build_provider({"type": "ollama"})
    assert calls[-1] == {"base_url": None, "api_key": None}


@pytest.mark.parametrize("name", ["openai/", "ollama/", "vllm/", "anthropic/", "bedrock/", "bedrock:", "bedrock-profile/", "missing"])
def test_invalid_dynamic_model_names(empty_registry, name):
    with pytest.raises(KeyError):
        llms.build_model(name)


@pytest.mark.parametrize("name", ["openai/custom", "openrouter/vendor/model", "anthropic/custom"])
def test_dynamic_models_require_their_own_credentials(empty_registry, name):
    with pytest.raises(RuntimeError, match="Missing environment variable"):
        llms.build_model(name)


@pytest.mark.parametrize("name", ["bedrock/model", "bedrock:model", "bedrock-profile/profile"])
def test_bedrock_dynamic_names_preserve_ids_and_session_settings(empty_registry, monkeypatch, name):
    calls = []
    monkeypatch.setenv("AWS_DEFAULT_REGION", "region-fallback")
    monkeypatch.setenv("AWS_PROFILE", "fixture-profile")
    monkeypatch.setattr(llms, "BedrockProvider", lambda **kwargs: calls.append(kwargs) or "provider")
    model = llms.build_model(name)
    assert calls == [{"region": "region-fallback", "profile": "fixture-profile"}]
    assert model.model_id == ("profile" if name.startswith("bedrock-profile") else "model")
    assert model._default_max_tokens == 4096


def test_anthropic_and_ollama_dynamic_factories(empty_registry, monkeypatch):
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture")
    monkeypatch.setattr(llms, "AnthropicProvider", lambda **kw: calls.append(kw) or "anthropic")
    assert llms.build_model("anthropic/claude").model_id == "claude"
    assert calls == [{"api_key": "fixture"}]
    monkeypatch.setattr(llms, "OllamaProvider", lambda: "ollama")
    assert llms.build_model("ollama/local")._provider == "ollama"


@pytest.mark.parametrize("spec,providers,message", [
    ({"provider": "missing", "model": "x"}, {}, "unknown provider"),
    ({"provider": "local"}, {"local": {"type": "ollama"}}, "must define"),
    ({"type": "bad", "id": "x"}, {}, "Unknown model type"),
])
def test_yaml_model_configuration_errors(monkeypatch, spec, providers, message):
    monkeypatch.setattr(llms, "_available_specs", lambda: (providers, {"alias": spec}))
    monkeypatch.setattr(llms, "_build_provider", lambda spec: object())
    with pytest.raises((ValueError, RuntimeError), match=message):
        llms.build_model("alias")


def test_plugin_alias_credentials_and_legacy_bedrock(monkeypatch):
    specs = {
        "plugin": {"id": "plugin-id", "key_env": "TEST_PLUGIN_KEY"},
        "bedrock-alias": {"type": "bedrock", "id": "deployment", "max_tokens": 123},
    }
    monkeypatch.setattr(llms, "_available_specs", lambda: ({}, specs))
    plugin = SimpleNamespace()
    monkeypatch.setattr(llms.llm, "get_model", lambda name: plugin if name == "plugin-id" else None)
    with pytest.raises(RuntimeError, match="TEST_PLUGIN_KEY"):
        llms.build_model("plugin")
    monkeypatch.setenv("TEST_PLUGIN_KEY", "fixture")
    assert llms.build_model("plugin") is plugin
    assert plugin.key == "fixture"
    monkeypatch.setattr(llms, "BedrockProvider", lambda **kw: "provider")
    models = llms.build_models(["plugin", "bedrock-alias"])
    assert models["bedrock-alias"].model_id == "deployment"
    assert models["bedrock-alias"]._default_max_tokens == 123


def test_bedrock_session_initialization(monkeypatch):
    calls = []
    session = SimpleNamespace(client=lambda service: calls.append(service) or "client")
    monkeypatch.setattr(llms.boto3, "Session", lambda **kw: calls.append(kw) or session)
    provider = llms.BedrockProvider(region="test-region", profile="test-profile")
    assert calls == [{"region_name": "test-region", "profile_name": "test-profile"}, "bedrock-runtime"]
    assert provider._client == "client"
    assert provider._unsupported_inference_fields == {}


def test_bedrock_native_fallback_only_for_unsupported_anthropic_converse():
    class Unsupported(Exception):
        response = {"Error": {"Code": "UnknownOperationException"}}

    calls = []

    def converse(**kwargs):
        raise Unsupported("Converse unavailable")

    def invoke_model(**kwargs):
        calls.append(kwargs)
        body = {"content": [{"type": "text", "text": " first"}, {"type": "image"}, {"type": "text", "text": " second "}]}
        return {"body": io.BytesIO(json.dumps(body).encode())}

    provider = llms.BedrockProvider.__new__(llms.BedrockProvider)
    provider._client = SimpleNamespace(converse=converse, invoke_model=invoke_model)
    result = provider.generate(model_id="anthropic.claude", prompt="code", temperature=0.2, max_tokens=77)
    assert result.text() == "first second"
    body = json.loads(calls[0]["body"])
    assert body == {
        "anthropic_version": "bedrock-2023-05-31", "max_tokens": 77, "temperature": 0.2,
        "messages": [{"role": "user", "content": [{"type": "text", "text": "code"}]}],
    }
    assert result.json()["provider"] == "bedrock"
    with pytest.raises(RuntimeError, match="unsafe"):
        provider.generate(model_id="amazon.nova", prompt="code", temperature=0.2)
    assert len(calls) == 1


def test_anthropic_provider_joins_text_blocks_and_keeps_native_evidence(monkeypatch):
    calls = []
    native = {"usage": {"output_tokens": 2}}
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text=" first"), SimpleNamespace(type="tool_use"), SimpleNamespace(type="text", text=" second ")],
        model_dump=lambda: native,
    )
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: calls.append(kw) or response))
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=lambda **kw: client))
    provider = llms.AnthropicProvider(api_key="fixture")
    result = provider.generate(model_id="claude", prompt="code", temperature=0, max_completion_tokens=78)
    assert result.text() == "first second"
    assert calls == [{"model": "claude", "messages": [{"role": "user", "content": "code"}], "temperature": 0, "max_tokens": 78}]
    assert result.json() == {"provider": "anthropic", "model": "claude", "response": native}


def test_temperature_retry_preserves_other_parameters():
    class Unsupported(Exception):
        status_code = 422

    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        if "temperature" in kwargs:
            raise Unsupported("temperature is unsupported")
        return "ok"

    original = {"temperature": 0, "max_tokens": 100, "model": "deployment"}
    assert llms._request_with_optional_temperature(create, original) == "ok"
    assert calls == [original, {"max_tokens": 100, "model": "deployment"}]
    assert original["temperature"] == 0


def test_experiment_openai_responses_uses_fixed_budget_and_no_transport_retries(monkeypatch):
    constructor, requests = [], []
    def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(output_text="program", model_dump=lambda: {"status": "completed"})
    def sdk(**kwargs):
        constructor.append(kwargs)
        return SimpleNamespace(responses=SimpleNamespace(create=create))

    monkeypatch.setattr(llms, "OpenAI", sdk)
    provider = llms.OpenAICompatibleProvider(
        base_url="https://api.openai.com/v1", api_key="fixture",
        protocol={"timeout": 600, "api": "responses", "omit_temperature": True,
                  "parameters": {"reasoning": {"effort": "medium"}}},
    )
    result = provider.generate(model_id="gpt-6.2-astra", prompt="Generate C", temperature=0.7, max_completion_tokens=16384)
    assert constructor[0]["timeout"] == 600
    assert constructor[0]["max_retries"] == 0
    assert requests == [{"model": "gpt-6.2-astra", "input": "Generate C", "max_output_tokens": 16384, "reasoning": {"effort": "medium"}}]
    assert "input" not in result.json()["request_parameters"]


def test_experiment_chat_does_not_repeat_an_unsupported_request(monkeypatch):
    class Unsupported(Exception):
        status_code = 400

    requests = []
    def create(**kwargs):
        requests.append(kwargs)
        raise Unsupported("temperature is unsupported")
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(llms, "OpenAI", lambda **kwargs: client)
    provider = llms.OpenAICompatibleProvider(
        base_url="http://local.test/v1", api_key="fixture",
        protocol={"timeout": 600, "api": "chat", "parameters": {"top_p": 0.95}},
    )
    with pytest.raises(Unsupported):
        provider.generate(model_id="deployment", prompt="code", temperature=0.7, max_tokens=16384)
    assert len(requests) == 1
    assert requests[0]["top_p"] == 0.95 and requests[0]["max_tokens"] == 16384


def test_chat_rejecting_both_token_parameter_names_is_not_retried_forever(monkeypatch):
    class Unsupported(Exception):
        status_code = 400

    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        parameter = "max_tokens" if "max_tokens" in kwargs else "max_completion_tokens"
        raise Unsupported(f"{parameter} is unsupported")

    monkeypatch.setattr(llms, "OpenAI", lambda **kw: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    provider = llms.OpenAICompatibleProvider(base_url="http://local.test", api_key="fixture")
    with pytest.raises(Unsupported):
        provider.generate(model_id="custom", prompt="code", temperature=0, max_tokens=100)
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == calls[1]["max_completion_tokens"] == 100
