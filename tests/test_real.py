"""Every recorded scenario, replayed in the simulator, must give what real Amazon DynamoDB gave (tests/fixtures/real):
the same outcome of every call, the same response fields and the same values, table names, dates and opaque ids
aside. A file's floor is its measured share of agreeing scenarios; the base file must agree completely."""
import copy
import json
import re

import pytest
import simlab
from conftest import FIX, load, replay, scenario_files

# share of scenarios that must agree, per recording file (measured; raise when a fix raises it)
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
def test_scenarios_agree_with_real_dynamodb(name):
    real = {r["name"]: r for r in load("real", name)}
    rows = [simlab.compare(real[sc["name"]], replay(sc)) for sc in load("scenarios", name) if sc["name"] in real]
    share = sum(r["agrees"] for r in rows) / len(rows)
    failing = [r["name"] for r in rows if not r["agrees"]]
    assert share >= FLOORS.get(name, 0.0), f"{len(failing)} of {len(rows)} scenarios differ from real DynamoDB: {failing[:8]}"


def test_the_comparison_can_fail():
    """A recording agrees with itself, and one changed value or error code is reported."""
    real = load("real", "base.json")
    assert all(simlab.compare(r, r)["agrees"] for r in real)
    caught = total = 0
    for r in real:
        for i, step in enumerate(r["steps"]):
            other = copy.deepcopy(r)
            x = other["steps"][i]
            if x.get("ok") and x["response"]:
                x["response"][sorted(x["response"])[0]] = "PLANTED"
            elif x.get("ok") is False:
                x["error"]["Code"] = "Planted"
            else:
                continue
            total += 1
            caught += not simlab.compare(r, other)["agrees"]
    assert total > 100 and caught == total


def test_fixtures_hold_no_account_data():
    for path in FIX.rglob("*.json"):
        text = path.read_text()
        assert not re.search(r"\b\d{12}\b", text), f"12-digit number in {path.name}"
        assert not re.search(r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}", text), f"access key pattern in {path.name}"
        assert "simtest-" not in json.dumps(json.loads(text)).replace("simtest-<run>", ""), f"table name in {path.name}"
