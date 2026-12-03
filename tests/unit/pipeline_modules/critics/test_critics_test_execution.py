import pytest

from spec2code.pipeline_modules.critics import critics_test_execution


@pytest.mark.unit
@pytest.mark.critics
def test_test_execution_requires_nonempty_passing_evidence(tmp_path, monkeypatch):
    executable = tmp_path / "tests.out"
    executable.write_text("binary", encoding="utf-8")
    monkeypatch.setattr(
        critics_test_execution,
        "run_command",
        lambda command, timeout, cwd=None: ("18 tests passed", "", True, 0, {}),
    )

    result = critics_test_execution.TestExecutionCritic().run({
        "c_file_path": str(tmp_path / "candidate.c"),
        "context": {"compiled_output_path": str(executable)},
    })

    assert result["outcome"] == "passed"
    assert result["metrics"]["output_bytes"] > 0


@pytest.mark.unit
@pytest.mark.critics
def test_test_execution_treats_nonzero_exit_as_repairable_failure(tmp_path, monkeypatch):
    executable = tmp_path / "tests.out"
    executable.write_text("binary", encoding="utf-8")
    monkeypatch.setattr(
        critics_test_execution,
        "run_command",
        lambda command, timeout, cwd=None: ("17 passed, 1 failed", "", True, 1, {}),
    )

    result = critics_test_execution.TestExecutionCritic().run({
        "c_file_path": str(tmp_path / "candidate.c"),
        "context": {"compiled_output_path": str(executable)},
    })

    assert result["outcome"] == "failed_verification"
    assert result["repairable"] is True


@pytest.mark.unit
@pytest.mark.critics
def test_test_execution_rejects_empty_evidence(tmp_path, monkeypatch):
    executable = tmp_path / "tests.out"
    executable.write_text("binary", encoding="utf-8")
    monkeypatch.setattr(
        critics_test_execution,
        "run_command",
        lambda command, timeout, cwd=None: ("", "", True, 0, {}),
    )

    result = critics_test_execution.TestExecutionCritic().run({
        "c_file_path": str(tmp_path / "candidate.c"),
        "context": {"compiled_output_path": str(executable)},
    })

    assert result["outcome"] == "tool_error"
    assert result["reason"] == "missing_evidence"
