from __future__ import annotations

import math
from spec2code.pipeline_modules.critics.outcomes import is_repairable


def assert_critic_result_shape(result: dict) -> None:
    required = {"tool", "success", "score", "summary", "metrics", "findings", "raw_output"}
    missing = required.difference(result.keys())
    assert not missing, f"Missing critic result keys: {sorted(missing)}"
    assert isinstance(result["tool"], str) and result["tool"]
    assert isinstance(result["success"], bool)
    assert isinstance(result["score"], (int, float)) and not isinstance(result["score"], bool)
    assert math.isfinite(result["score"]) and 0 <= result["score"] <= 1
    assert isinstance(result["summary"], str)
    assert isinstance(result["metrics"], dict)
    assert isinstance(result["raw_output"], str)
    assert isinstance(result["findings"], list)
    if "outcome" in result:
        assert result["outcome"] in {"passed", "failed_verification", "tool_error", "timed_out", "skipped"}
        assert result["success"] is (result["outcome"] == "passed")
        assert result["repairable"] is is_repairable(result)
    for finding in result["findings"]:
        assert finding["severity"] in {"info", "warning", "error"}
        assert isinstance(finding["message"], str)
        assert finding.get("location") is None or isinstance(finding["location"], dict)
