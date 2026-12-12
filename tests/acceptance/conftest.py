import json
from pathlib import Path

import pytest

from tradegraph.kb.loader import ENGINE_PROFILE_ID, compile_kb
from tradegraph.kb.validation import resolve_runtime_classpath


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def compiled():
    return compile_kb(ROOT / "knowledge/tradegraph.ttl", ENGINE_PROFILE_ID)


@pytest.fixture(scope="session")
def classpath():
    return resolve_runtime_classpath(ROOT / "semantic/pom.xml")


@pytest.fixture(scope="session")
def cases():
    rows = (ROOT / "eval/cases.jsonl").read_text(encoding="utf-8").splitlines()
    cases = {}
    for line in rows:
        case = json.loads(line)
        assert case["id"] not in cases, case["id"]
        cases[case["id"]] = case
    return cases
