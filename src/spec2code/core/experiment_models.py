"""Provider registry validation and catalog-only experiment preflight."""

import json
import os
import shutil
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import yaml


_REQUEST_OPTIONS = {"reasoning", "reasoning_effort", "thinking", "output_config", "top_p", "extra_body"}
_EXTRA_OPTIONS = {"top_k", "repetition_penalty", "chat_template_kwargs"}


def validate_registry(text: str, expected: dict):
    registry = yaml.safe_load(text)
    if not isinstance(registry, dict) or set(registry.get("models", {})) != set(expected):
        raise ValueError("The provider registry must define the six exact experiment aliases.")
    providers = registry.get("providers", {})
    models = registry["models"]
    for alias, model_id in expected.items():
        spec = models[alias]
        provider = providers.get(spec.get("provider"), {})
        protocol = spec.get("protocol", {})
        parameters = protocol.get("parameters", {})
        if spec.get("model") != model_id or provider.get("type") not in {"openai-compatible", "anthropic"}:
            raise ValueError(f"{alias}: unexpected model or provider.")
        if [spec[key] for key in ("max_tokens", "max_completion_tokens") if key in spec] != [16384]:
            raise ValueError(f"{alias}: expected a single 16,384-token request limit.")
        if protocol.get("timeout") != 600:
            raise ValueError(f"{alias}: expected a 600-second request timeout.")
        if set(parameters) - _REQUEST_OPTIONS or set(parameters.get("extra_body", {})) - _EXTRA_OPTIONS:
            raise ValueError(f"{alias}: unexpected request options.")
        if provider.get("api_key") not in (None, "not-required"):
            raise ValueError("Keep provider keys out of the frozen registry.")
    return registry


def _catalog(provider: dict) -> set[str]:
    # Import the normal provider module so existing environment/.env loading applies.
    from spec2code.pipeline_modules.llms import _env

    key_env = provider.get("api_key_env")
    key = _env(key_env) if key_env else None
    if not key and provider.get("api_key") != "not-required":
        raise RuntimeError(f"Missing environment variable {key_env}.")
    if provider["type"] == "anthropic":
        base = "https://api.anthropic.com/v1"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        url_env = provider.get("base_url_env")
        base = (_env(url_env) if url_env else None) or provider.get("base_url")
        if not base:
            raise RuntimeError(f"Missing model catalog URL ({url_env}).")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
    with urlopen(Request(base.rstrip("/") + "/models", headers=headers), timeout=15) as response:
        data = json.load(response)["data"]
    return {entry["id"].removeprefix("models/") for entry in data}


def _check_tools(solvers: tuple) -> tuple[dict, list[str]]:
    versions = {"python": sys.version.split()[0]}
    errors = []
    for program, args in (
        ("gcc", ["--version"]), ("cppcheck", ["--version"]), ("frama-c", ["-version"]),
        ("why3", ["--version"]), ("z3", ["--version"]), ("cvc5", ["--version"]),
        ("yices", ["--version"]), ("alt-ergo", ["--version"]),
    ):
        if not shutil.which(program):
            errors.append(f"{program} is not on PATH.")
            continue
        try:
            result = subprocess.run([program, *args], capture_output=True, text=True, timeout=15, check=True)
            versions[program] = (result.stdout or result.stderr).splitlines()[0]
        except (OSError, subprocess.SubprocessError, IndexError):
            errors.append(f"Could not read the {program} version.")
    if "why3" in versions:
        try:
            detected = subprocess.run(
                ["why3", "config", "list-provers"], capture_output=True, text=True, timeout=15, check=True,
            ).stdout.lower()
            for solver in solvers:
                if solver not in detected:
                    errors.append(f"Why3 does not list {solver}; run why3 config detect.")
        except (OSError, subprocess.SubprocessError):
            errors.append("Could not read the Why3 prover catalog.")
    if "frama-c" in versions:
        try:
            plugins = subprocess.run(
                ["frama-c", "-plugins"], capture_output=True, text=True, timeout=15, check=True,
            ).stdout
            if "vernfr" not in plugins.lower():
                errors.append("Frama-C does not list the VerNFR plug-in.")
            else:
                options = subprocess.run(
                    ["frama-c", "-nfr-h"], capture_output=True, text=True, timeout=15, check=True,
                ).stdout
                if "-nfr-no-acsl" not in options:
                    errors.append("The installed VerNFR plugin is older than the Spec2Code OPAM pin; reinstall the pinned dependencies.")
        except (OSError, subprocess.SubprocessError):
            errors.append("Could not inspect Frama-C plug-ins.")
    if "cppcheck" in versions:
        from spec2code.pipeline_modules.critics.critics_cppcheck_misra import CppcheckMisraCritic

        if not CppcheckMisraCritic("")._find_misra_script():
            errors.append("Cppcheck's MISRA addon was not found.")
    return versions, errors


def check_readiness(text: str, expected: dict, solvers: tuple, *, model: str | None = None) -> tuple[dict, list[str]]:
    registry = validate_registry(text, expected)
    versions, errors = _check_tools(solvers)
    catalogs = {}
    selected = expected if model is None else {model: expected[model]}
    for alias, model_id in selected.items():
        provider_name = registry["models"][alias]["provider"]
        if provider_name not in catalogs:
            try:
                catalogs[provider_name] = _catalog(registry["providers"][provider_name])
            except HTTPError as exc:
                catalogs[provider_name] = None
                errors.append(f"{provider_name} model catalog returned HTTP {exc.code}.")
            except (OSError, URLError, RuntimeError, ValueError, KeyError) as exc:
                catalogs[provider_name] = None
                detail = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
                errors.append(f"{provider_name} model catalog unavailable: {detail}")
        if catalogs[provider_name] is not None and model_id not in catalogs[provider_name]:
            errors.append(f"{provider_name} does not list the exact model {model_id}.")
    return versions, errors


def check_bedrock_queue(model: str, region: str, solvers: tuple) -> tuple[dict, list[str]]:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError
    from spec2code.pipeline_modules.llms import _env

    versions, errors = _check_tools(solvers)
    try:
        client = boto3.Session(profile_name=_env("AWS_PROFILE"), region_name=region).client(
            "bedrock", config=Config(connect_timeout=10, read_timeout=10, retries={"total_max_attempts": 1})
        )
        availability = client.get_foundation_model_availability(modelId=model.removeprefix("bedrock/"))
    except ClientError as exc:
        errors.append(f"Bedrock access check for {model} in {region}: {exc.response['Error']['Code']}.")
    except (BotoCoreError, AttributeError) as exc:
        errors.append(f"Bedrock access check for {model} in {region}: {type(exc).__name__}. Check AWS login and SDK.")
    else:
        for field, expected in (("authorizationStatus", "AUTHORIZED"),
                                ("entitlementAvailability", "AVAILABLE"), ("regionAvailability", "AVAILABLE")):
            if availability.get(field) != expected:
                errors.append(f"Bedrock {model} in {region}: {field}={availability.get(field, 'unknown')}.")
    return versions, errors
