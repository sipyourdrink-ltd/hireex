"""Reviewed public artifacts remain data, including when a PR supplies the pins."""

import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "published_consumer", Path(__file__).parents[1] / "scripts/published_consumer.py"
)
assert SPEC and SPEC.loader
consumer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(consumer)


def fixture():
    return {
        "tag": "v0.5.0",
        "digest": "sha256:" + "a" * 64,
        "installer_sha256": "b" * 64,
        "previous_tag": "",
        "previous_digest": "",
        "previous_installer_sha256": "",
    }


def test_reviewed_file_uses_the_same_pins_contract_as_manual_input(tmp_path, monkeypatch):
    document = fixture()
    path = tmp_path / "pins.json"
    path.write_text(json.dumps(document))
    values = consumer.read_pins_file(path)
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    assert (
        consumer.pins()
        == consumer.pins(values=values)
        == (
            "v0.5.0",
            "sha256:" + "a" * 64,
            "b" * 64,
        )
    )
    assert consumer.pins("PREVIOUS_") is None


@pytest.mark.parametrize(
    "change",
    [
        {"tag": "v0.5.0\nOTHER=value"},
        {"tag": "$(command)"},
        {"digest": "sha256:" + "a" * 63},
        {"installer_sha256": 5},
        {"previous_tag": "v0.4.0"},
        {"GITHUB_TOKEN": "not-an-input"},
    ],
)
def test_invalid_or_partial_inputs_are_rejected_before_any_execution(tmp_path, change):
    path = tmp_path / "pins.json"
    path.write_text(json.dumps(fixture() | change))
    with pytest.raises(SystemExit):
        consumer.read_pins_file(path)


@pytest.mark.parametrize(
    "content", ["[]", "{}", "{", '{"tag":"v0.4.0","tag":"v0.5.0"}', " " * 4097]
)
def test_ambiguous_malformed_or_large_files_are_rejected(tmp_path, content):
    path = tmp_path / "pins.json"
    path.write_text(content)
    with pytest.raises(SystemExit):
        consumer.read_pins_file(path)


def test_file_cannot_follow_a_symlink(tmp_path):
    target = tmp_path / "target.json"
    target.write_text(json.dumps(fixture()))
    path = tmp_path / "pins.json"
    path.symlink_to(target)
    with pytest.raises(SystemExit):
        consumer.read_pins_file(path)


@pytest.mark.parametrize(
    ("headline", "version", "job_id", "saved", "archived"),
    [
        ("other-run", 1, "expected", True, False),
        ("current-run", 2, "expected", True, False),
        ("current-run", 1, "other-job", True, False),
        ("current-run", 1, "expected", False, False),
        ("current-run", 1, "expected", True, True),
    ],
)
def test_upgrade_rejects_changed_data(monkeypatch, headline, version, job_id, saved, archived):
    responses = {
        "/api/settings/profile": {"version": version, "profile": {"headline": headline}},
        "/api/jobs?action=saved&archived=false": {
            "items": [{"id": job_id, "action": "saved" if saved else "seen", "archived": archived}]
        },
    }
    monkeypatch.setattr(consumer, "request", lambda path: json.dumps(responses[path]))
    with pytest.raises(AssertionError):
        consumer.verify_saved("current-run", "expected")


def test_matching_data_is_read_back_from_both_endpoints(monkeypatch):
    calls = []

    def read(path):
        calls.append(path)
        if path == "/api/settings/profile":
            return b'{"version":1,"profile":{"headline":"current-run"}}'
        return b'{"items":[{"id":"expected","action":"saved","archived":false}]}'

    monkeypatch.setattr(consumer, "request", read)
    consumer.verify_saved("current-run", "expected")
    assert calls == ["/api/settings/profile", "/api/jobs?action=saved&archived=false"]
