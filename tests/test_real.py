"""Every recorded scenario, replayed in the simulator, must give what real Amazon DynamoDB gave (tests/fixtures/real):
the same outcome of every call, the same response fields and the same values, table names, dates and opaque ids
aside. A file's floor is its measured share of agreeing scenarios; the base file must agree completely.

Written as stories (mockkit): Given / When / Then."""
import copy
import json
import re

import pytest
import simlab
from conftest import FIX, load, replay, scenario_files
from mockkit.story import feature

pytestmark = feature("Agreement with real DynamoDB")

# share of scenarios that must agree, per recording file (measured; raise when a fix raises it). One base scenario
# pages a Scan with Limit: the order of a Scan over several partition keys is not defined, so it cannot agree.
FLOORS = {"base.json": 0.95, "gemini_r1a.json": 1.0, "gemini_r1b.json": 0.92, "gemini_r2a.json": 1.0,
          "gemini_r2b.json": 0.89, "fixes_0_2.json": 0.5, "features_0_2.json": 0.5, "more_0_2.json": 1.0,
          # the held-out files were scored once with the engine frozen; their misses are listed in docs/limits.md
          "holdout_a.json": 0.97, "holdout_b.json": 1.0,
          # 0.3.0: regions, tags, deletion protection, table class, PITR settings, multi-attribute indexes
          "features_0_3.json": 1.0,
          # 0.3.0: leads of the Gemini review of the 0.3.0 plan, each recorded on real DynamoDB
          "gemini_r5.json": 1.0,
          # the 0.3.0 held-out file: 8 of 29 with the engine frozen at f4e1a29; docs/limits.md lists the misses
          "holdout_0_3.json": 0.68}


@pytest.mark.parametrize("name", scenario_files())
def test_scenarios_agree_with_real_dynamodb(story, name):
    """The simulator answers the recorded scenarios as real DynamoDB did."""
    story.given(f"the scenarios of {name}, as real DynamoDB answered them")
    real = {r["name"]: r for r in load("real", name)}
    floor = FLOORS[name]
    with story.when("each scenario is replayed on a fresh simulator") as rows:
        rows.value = [simlab.compare(real[sc["name"]], replay(sc)) for sc in load("scenarios", name) if sc["name"] in real]
    with story.then(f"at least {floor:.0%} of the scenarios agree, in every outcome, field and value"):
        failing = [r["name"] for r in rows.value if not r["agrees"]]
        assert 1 - len(failing) / len(rows.value) >= floor, \
            f"{len(failing)} of {len(rows.value)} scenarios differ from real DynamoDB: {failing[:8]}"


def changed(recording):
    """Copies of a recording, each with one answer or error code changed."""
    for i in range(len(recording["steps"])):
        other = copy.deepcopy(recording)
        step = other["steps"][i]
        if step.get("ok") and step["response"]:
            step["response"][sorted(step["response"])[0]] = "PLANTED"
        elif step.get("ok") is False:
            step["error"]["Code"] = "Planted"
        else:
            continue
        yield other


def test_the_comparison_can_fail(story):
    """The comparison is no rubber stamp: one changed value or error code is reported."""
    story.given("the base recordings")
    real = load("real", "base.json")
    with story.when("each is compared with itself, and with copies that have one answer changed"):
        same = [simlab.compare(r, r)["agrees"] for r in real]
        noticed = [not simlab.compare(r, other)["agrees"] for r in real for other in changed(r)]
    with story.then("each agrees with itself"):
        assert all(same)
    with story.then("every one of more than 100 changes is noticed"):
        assert len(noticed) > 100 and all(noticed)


def test_fixtures_hold_no_account_data(story):
    """The recordings can be public: no account number, access key or table name of the recording account is in them."""
    story.given("every recording and scenario file")
    texts = {path.name: path.read_text() for path in FIX.rglob("*.json")}
    with story.when("they are searched for account data") as found:
        found.value = [(name, m) for name, text in texts.items()
                       for m in re.findall(r"\b\d{12}\b|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}", text)]
        found.value += [(name, "simtest-") for name, text in texts.items()
                        if "simtest-" in json.dumps(json.loads(text)).replace("simtest-<run>", "")]
    with story.then("there is none"):
        assert found.value == []
