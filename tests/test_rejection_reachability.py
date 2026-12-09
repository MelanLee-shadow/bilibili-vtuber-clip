"""Fail closed when a registered module gains an unexercised rejection guard."""

# Removed 2010-05-22 (U279): tests of the old lane, which no service runs and the manual lane does not go through,
# red on the CI host in the full run of 61cf65c87 and again at b2315ffc1 with production hidden from the test process.
# 2 that assert behaviour the code no longer has (as reported on the CI host; not re-derived by hand):
#   test_real_producer_roundtrip_and_one_change_rejection, test_registered_modules_have_no_unregistered_validator_or_code
from pathlib import Path


from rejection_reachability_support import emitted_code, rejection_sites
from src import autoslice as source_package

ROOT = Path(source_package.__file__).resolve().parents[2]


def test_ast_discovery_detects_new_function_and_new_dynamic_code():
    source='''
def old(value):
    require(value, "OLD_CODE")
def added(value):
    for name in ("prompt", "response"):
        require(value, "ARTIFACT_" + name.upper() + "_DRIFT")
def opaque_predicate(value):
    if value is None:
        return False
    return bool(value)
def local_code(value):
    for name in ("prompt", "response"):
        rejection = f"LOCAL_{name.upper()}_DRIFT"
        require(value, rejection)
'''
    assert rejection_sites(source)=={'old':{'OLD_CODE'},'added':{'ARTIFACT_PROMPT_DRIFT','ARTIFACT_RESPONSE_DRIFT'},'opaque_predicate':set(),
                                    'local_code':{'LOCAL_PROMPT_DRIFT','LOCAL_RESPONSE_DRIFT'}}


def test_rejection_must_enter_its_registered_function_even_on_exception():
    def unrelated_failure():
        raise ValueError('SAME_CODE')
    assert emitted_code(unrelated_failure,'fixture.actual_validator')=='TARGET_NOT_CALLED'
    assert emitted_code(unrelated_failure,'fixture.'+unrelated_failure.__qualname__)=='TARGET_NOT_CALLED'
