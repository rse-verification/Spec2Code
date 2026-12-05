import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from spec2code.core.pipeline_executor import execute_pipeline_prepared
from spec2code.pipeline_modules.config_loader import load_and_prepare_configs
from tests.support.factories import write_config


@pytest.mark.native
@pytest.mark.parametrize("returned,entry_result,call_arg,unproved_goal", [
    (1, 1, 1, None),
    (2, 1, 1, "one_ensures"),
    (1, 2, 1, "entry_ensures"),
    (1, 1, 0, "one_requires"),
])
def test_wp_checks_helper_and_supplied_entry_contracts(tmp_path, returned, entry_result, call_arg, unproved_goal):
    if not shutil.which("frama-c") or not shutil.which("z3"):
        pytest.skip("Frama-C and Z3 are required")
    (tmp_path / "requirements.txt").write_text("The entry function returns one.", encoding="utf-8")
    (tmp_path / "unit.is").write_text("int entry(void);", encoding="utf-8")
    (tmp_path / "headers").mkdir()
    (tmp_path / "verification.h").write_text(
        '#include "unit.c"\n'
        f"/*@ assigns \\nothing; ensures \\result == {entry_result}; */\nint entry(void);\n",
        encoding="utf-8",
    )
    path = tmp_path / "config.json"
    write_config(path, [{
        "name": "annotated", "case_study": "unit", "selected_prompt_template": "zero-shot",
        "llms_used": ["test-llm"], "n_programs_generated": 1, "output_folder": "out",
        "natural_spec_path": "requirements.txt", "interface_path": "unit.is",
        "headers_dir": "headers", "include_dirs": [], "headers_manifest": {},
        "verification_header_path": "verification.h",
        "critics": ["framac-wp"], "critic_options": {"framac-wp": {"cache": "none"}},
        "generation_policy": {"preset": "modular-verified"},
    }])
    config = load_and_prepare_configs(str(path), solvers=["z3"])[0]
    source = (
        '#include "unit.h"\n'
        "/*@ requires x > 0; assigns \\nothing; ensures \\result == 1; */\n"
        f"static int one(int x) {{ return {returned}; }}\n"
        f"int entry(void) {{ return one({call_arg}); }}\n"
    )
    response = SimpleNamespace(text=lambda: json.dumps({"c": source, "h": "int entry(void);\n"}))
    runtime = SimpleNamespace(llms_available={"test-llm": SimpleNamespace(prompt=lambda *args, **kwargs: response)})
    result = execute_pipeline_prepared(config, runtime=runtime)
    sample = Path(config.output_folder) / "test-llm" / "sample_000" / "output.json"
    critic, = json.loads(sample.read_text(encoding="utf-8"))["critics_results"]
    assert result is (unproved_goal is None), critic["raw_output"]
    if unproved_goal:
        # Why3 may report an invalid obligation as a solver timeout.
        assert critic["outcome"] in {"failed_verification", "timed_out"}, critic["raw_output"]
        assert any(unproved_goal in finding["message"] for finding in critic["findings"])
