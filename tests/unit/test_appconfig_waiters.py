import json
from pathlib import Path


def test_appconfig_environment_waiter_uses_service_enum_values():
    data_dir = Path(__file__).resolve().parents[2] / "botocore" / "data" / "appconfig" / "2019-10-09"
    service = json.loads((data_dir / "service-2.json").read_text(encoding="utf-8"))
    waiters = json.loads((data_dir / "waiters-2.json").read_text(encoding="utf-8"))

    valid_states = set(service["shapes"]["EnvironmentState"]["enum"])
    acceptors = waiters["waiters"]["EnvironmentReadyForDeployment"]["acceptors"]
    expected_values = [acc["expected"] for acc in acceptors]

    assert expected_values == ["READY_FOR_DEPLOYMENT", "ROLLED_BACK", "REVERTED"]
    assert all(val in valid_states for val in expected_values)
