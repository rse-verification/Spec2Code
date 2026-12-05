import pytest

from spec2code.core.generation_policy import annotation_violation, prompt_instructions, resolve_policy


@pytest.mark.parametrize("preset,functions,loops,annotations,assertions", [
    ("restricted", "entry-only", "forbid", "none", "none"),
    ("modular-c", "static-helpers", "forbid", "none", "none"),
    ("modular-verified", "static-helpers", "forbid", "helpers", "acsl"),
    ("loop-verified", "static-helpers", "invariants", "helpers", "acsl"),
])
def test_preset_policy(preset, functions, loops, annotations, assertions):
    policy = resolve_policy({"preset": preset})
    assert (policy["functions"], policy["loops"], policy["annotations"], policy["assertions"]) == (
        functions, loops, annotations, assertions,
    )
    assert resolve_policy(policy) == policy


@pytest.mark.parametrize("value,message", [
    (None, "must be an object"),
    ({"preset": []}, "Unknown"),
    ({"functions": []}, "Invalid"),
    ({"include_headers": 0}, "boolean"),
    ({"extra": True}, "Unknown"),
    ({"preset": "restricted", "loops": "allow"}, "custom"),
])
def test_invalid_policy(value, message):
    with pytest.raises(ValueError, match=message):
        resolve_policy(value)


def test_custom_prompt_distinguishes_assertions_and_loop_annotations():
    policy = resolve_policy({"loops": "invariants", "assertions": "runtime"})
    assert "Every loop must have an ACSL loop invariant" in prompt_instructions(policy)
    assert "Runtime assert is allowed; do not emit ACSL assertions." in prompt_instructions(policy)


def test_allows_supported_annotations_and_ignores_comment_like_literals():
    source = r'''
const char *marker = "/*@ admit requires \false; */";
/*@ assigns \nothing;
  @ ensures \forall integer x; x == x;
  @ ensures \result == 1;
  @*/
static int one(void) {
    /*@ assert \true; */
    return 1;
}
int entry(void) {
    int i = 0;
    /*@ loop invariant 0 <= i <= 2;
      @ loop assigns i;
      @ loop variant 2-i; */
    for (; i < 2; i++) {}
    return one();
}
'''
    assert annotation_violation(resolve_policy({"preset": "loop-verified"}), source, "int entry(void);") is None


@pytest.mark.parametrize("preset,source,header", [
    ("restricted", "/*@ assert 1; */", ""),
    ("modular-verified", "", "/*@ ensures 1; */"),
    ("modular-verified", "/*@ requires 0; */ int entry(void) {return 1;}", ""),
    ("modular-verified", "/*@ assigns \\nothing; */ static int helper(void);", ""),
    ("modular-verified", "/*@ assigns \\nothing; admit ensures 0; */ static void f(void) {}", ""),
    ("modular-verified", "/*@ axiomatic X {} */", ""),
    ("modular-verified", "/*@ assert 1; admit assert 0; */", ""),
    ("modular-verified", "/*@ loop invariant 1; */ while (1) {}", ""),
    ("loop-verified", "/*@ loop pragma UNROLL 3; */ while (1) {}", ""),
    ("loop-verified", "/\\\n*@ admit requires 0; */ static void f(void) {}", ""),
])
def test_rejects_annotations_outside_selected_policy(preset, source, header):
    assert annotation_violation(resolve_policy({"preset": preset}), source, header)
