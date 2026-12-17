"""Shuush sends the request branch of kuwai's contracts/plan.v1.schema.json."""
import json
from pathlib import Path

import pytest

from test_voice_act import CAT, w


@pytest.fixture
def request_payload():
    parsed = w.parse("workspace 2, come back here", CAT, alias={})
    assert parsed is not None
    origin = {"monitor": "DP-3", "workspace": 12, "window": "0xa1"}
    return json.loads(json.dumps(parsed.request(origin, ref="a" * 80)))


def test_voice_plan_request(request_payload):
    assert request_payload == {
        "v": 1,
        "principal": "owner-voice",
        "origin": {"monitor": "DP-3", "workspace": 12, "window": "0xa1"},
        "ref": "a" * 64,
        "steps": [
            {"action": "workspace.go", "args": {"workspace": 2}},
            {"action": "origin.return", "args": {}},
        ],
    }


def test_voice_plan_matches_kuwai_schema(request_payload):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(__file__).parent / "fixtures/plan.v1.schema.json").read_text())
    jsonschema.validate(request_payload, schema)
