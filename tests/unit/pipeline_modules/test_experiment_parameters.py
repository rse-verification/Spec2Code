from __future__ import annotations

import pytest

from spec2code.pipeline_modules import experiment_parameters


@pytest.mark.unit
def test_initialize_llms_keeps_dynamic_bedrock_names(monkeypatch):
    monkeypatch.setattr(experiment_parameters.llms, "available_model_names", lambda: ["gpt-4o-mini"])
    monkeypatch.setattr(
        experiment_parameters.llms,
        "build_models",
        lambda names: {n: object() for n in names},
    )
    monkeypatch.setattr(experiment_parameters.llms_test, "build_mock_models", lambda: {})

    models = experiment_parameters.initialize_llms(
        [
            "bedrock/anthropic.claude-3-5-sonnet-20240620-v1:0",
            "bedrock-profile/arn:aws:bedrock:eu-west-1:123456789012:inference-profile/ip-abc",
            "unknown-model",
        ]
    )

    assert "bedrock/anthropic.claude-3-5-sonnet-20240620-v1:0" in models
    assert "bedrock-profile/arn:aws:bedrock:eu-west-1:123456789012:inference-profile/ip-abc" in models
    assert "unknown-model" not in models


@pytest.mark.unit
def test_ensure_supported_llms_accepts_bedrock_slash_and_colon():
    experiment_parameters.ensure_supported_llms([
        "bedrock/anthropic.claude-3-5-sonnet-20240620-v1:0",
        "bedrock:anthropic.claude-3-5-sonnet-20240620-v1:0",
        "bedrock-profile/arn:aws:bedrock:eu-west-1:123456789012:inference-profile/ip-abc",
    ])


@pytest.mark.unit
def test_ensure_supported_llms_rejects_empty_bedrock_name():
    with pytest.raises(ValueError):
        experiment_parameters.ensure_supported_llms(["bedrock/"])


def test_initialize_all_models_merges_registered_and_mock_models(monkeypatch):
    real, mock = object(), object()
    monkeypatch.setattr(experiment_parameters.llms, "available_model_names", lambda: ["registered"])
    monkeypatch.setattr(experiment_parameters.llms, "build_models", lambda names: {name: real for name in names})
    monkeypatch.setattr(experiment_parameters.llms_test, "build_mock_models", lambda: {"test-llm": mock})
    assert experiment_parameters.initialize_llms() == {"registered": real, "test-llm": mock}
    assert experiment_parameters.initialize_llms(["test-llm", "unknown"]) == {"test-llm": mock}


def test_input_headers_are_sorted_and_non_headers_excluded(tmp_path):
    assert experiment_parameters.load_input_headers("") == []
    assert experiment_parameters.load_input_headers(str(tmp_path / "missing")) == []
    assert experiment_parameters._find_defined_types_filename("") == "defined_types.h"
    assert experiment_parameters._find_defined_types_filename(str(tmp_path)) == "defined_types.h"
    (tmp_path / "z.h").write_text("typedef int Z;")
    (tmp_path / "a.h").write_text("typedef int A;")
    (tmp_path / "ignore.c").write_text("int ignored;")
    assert experiment_parameters.load_input_headers(str(tmp_path)) == [
        {"filename": "a.h", "provides": "", "content": "typedef int A;"},
        {"filename": "z.h", "provides": "", "content": "typedef int Z;"},
    ]
    assert experiment_parameters._find_defined_types_filename(str(tmp_path)) == "a.h"
    (tmp_path / "defined_types.h").write_text("typedef int Value;")
    assert experiment_parameters._find_defined_types_filename(str(tmp_path)) == "defined_types.h"


@pytest.mark.parametrize("legacy", [False, True])
def test_input_loader_uses_configured_root_and_legacy_fallback(tmp_path, monkeypatch, legacy):
    monkeypatch.setattr(experiment_parameters, "CASE_STUDIES_ROOT", tmp_path / "managed")
    monkeypatch.setattr(experiment_parameters, "REPO_ROOT", tmp_path / "repo")
    # Synthetic fixture only; no external case-study files are read or changed.
    root = tmp_path / ("repo/case_studies/test" if legacy else "managed/test")
    (root / "headers").mkdir(parents=True)
    for filename, text in [("nlspec.txt", "Requirement"), ("interface.txt", "Interface"), ("signature.txt", "void step(void);")]:
        (root / filename).write_text(text)
    (root / "headers" / "types.h").write_text("typedef int Value;")
    result = experiment_parameters.get_case_study_inputs("test")
    assert result["input_natural_language_specification"] == "Requirement"
    assert result["input_interface"] == "Interface"
    assert result["input_signature"] == "void step(void);"
    assert result["input_types_header_filename"] == "types.h"
    assert result["input_headers"][0]["content"] == "typedef int Value;"
    assert result["headers_dir"] == str(root / "headers")
    with pytest.raises(ValueError, match="not a valid case study"):
        experiment_parameters.get_case_study_inputs("unsupported")


@pytest.mark.parametrize("value,message", [({}, "must be a list"), (["not-an-object"], "must be an object")])
def test_prompt_rejects_invalid_header_shapes(value, message):
    with pytest.raises(ValueError, match=message):
        experiment_parameters._format_input_headers(value)


@pytest.mark.parametrize("templates,name,message", [
    ({}, "missing", "Unknown template type"),
    ({"empty": None}, "empty", "is empty"),
    ({"empty": "  "}, "empty", "is empty"),
])
def test_prompt_requires_a_nonempty_known_template(monkeypatch, templates, name, message):
    monkeypatch.setattr(experiment_parameters, "load_prompt_templates", lambda: templates)
    with pytest.raises(ValueError, match=message):
        experiment_parameters.format_prompt(name, {})


@pytest.mark.parametrize("name", ["openrouter/", "bedrock-profile/", "bedrock:", "unknown"])
def test_model_name_validation_reports_invalid_entries(monkeypatch, name):
    monkeypatch.setattr(experiment_parameters.llms, "available_model_names", lambda: [])
    with pytest.raises(ValueError):
        experiment_parameters.ensure_supported_llms([name])


def test_model_name_validation_accepts_registered_mock_and_dynamic_router(monkeypatch):
    monkeypatch.setattr(experiment_parameters.llms, "available_model_names", lambda: ["registered"])
    experiment_parameters.ensure_supported_llms(["registered", "test-llm", "openrouter/vendor/model"])
