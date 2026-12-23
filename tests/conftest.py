import json
import sys
from pathlib import Path

import boto3
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import simlab  # noqa: E402

from dynamodb_simulator import Simulator  # noqa: E402

FIX = HERE / "fixtures"


def scenario_files() -> list:
    return sorted(p.name for p in (FIX / "real").glob("*.json"))


def replay(scenario: dict) -> dict:
    """Run one scenario in a fresh simulator and return its masked recording."""
    with Simulator() as sim:
        kw = dict(region_name=simlab.REGION, aws_access_key_id="testing", aws_secret_access_key="testing")
        client = boto3.client("dynamodb", **kw)
        client.__dict__["_streams_client"] = boto3.client("dynamodbstreams", **kw)    # stream calls go to their service
        return simlab.mask(simlab.run(scenario, client, clock=sim.clock))      # waits move the clock


@pytest.fixture()
def ddb():
    with Simulator() as sim:
        client = boto3.client("dynamodb", region_name="ap-southeast-1", aws_access_key_id="testing",
                              aws_secret_access_key="testing")
        client.simulator = sim
        yield client


def load(kind: str, name: str) -> list:
    return json.loads((FIX / kind / name).read_text())


# pyproject addopts switch the pytest11 entry point off here (so coverage sees the package imported), so the
# fixtures are loaded below; PLUGIN_INSTALLED tells test_docs whether a plain pytest run gets them
import importlib.metadata as _md  # noqa: E402

PLUGIN_INSTALLED = any(ep.value == "dynamodb_simulator.pytest_plugin" for ep in _md.entry_points(group="pytest11"))
pytest_plugins = ["dynamodb_simulator.pytest_plugin"]
