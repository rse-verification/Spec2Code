import json

import pytest

from spec2code.gui import run_server
from spec2code.workspace import discover_project


def _project(root):
    (root / "headers").mkdir(parents=True)
    (root / "nlspec.txt").write_text("Requirements")
    (root / "headers/controller.is").write_text("interface")
    (root / "headers/types.h").write_text("typedef int value_t;")
    return root


def test_generated_output_is_not_a_managed_input_project(tmp_path):
    input_root = tmp_path / "input"
    _project(input_root / "controller")
    _project(input_root / "output/llm_table_runs/model/sample_000")
    projects = run_server._list_managed_projects({"SPEC2CODE_WORKSPACE_ROOT": str(tmp_path / "workspace"), "SPEC2CODE_INPUT_ROOT": str(input_root)})
    assert [item["id"] for item in projects] == ["controller"]


def test_discovery_ignores_nested_output_when_selecting_source_interface(tmp_path):
    root = _project(tmp_path / "controller")
    _project(root / "output/old-model/sample_000")
    layout = discover_project(root)
    assert layout.ready
    assert layout.interface == root / "headers/controller.is"
    assert layout.spec == root / "nlspec.txt"
    assert layout.prompt_headers == {"types.h": ""}


def test_discovery_does_not_choose_arbitrary_requirements_from_multiple_copies(tmp_path):
    root = tmp_path / "controller"
    _project(root / "a")
    _project(root / "b")
    with pytest.raises(ValueError, match="Multiple.*requirements"):
        discover_project(root)
    # An explicit manifest remains authoritative.
    (root / "spec2code.project.json").write_text(json.dumps({"spec": "b/nlspec.txt", "interface": "b/headers/controller.is", "headers": "b/headers"}))
    assert discover_project(root).spec == root / "b/nlspec.txt"
