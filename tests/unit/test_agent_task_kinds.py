"""Enum-value + ``ref_ids()`` sanity tests for the A-12 TaskKind enum."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from core.agents.tasks import Task, TaskKind


def test_all_eight_enum_values_match_blueprint_spec() -> None:
    """Every TaskKind.value string is the blueprint-pinned identifier."""
    expected = {
        TaskKind.POLL_ATS: "poll_ats",
        TaskKind.PROBE_CAREERS_PAGE: "probe_careers_page",
        TaskKind.CRAWL_SIGNAL_CHANNEL: "crawl_signal_channel",
        TaskKind.RESOLVE_SIGNAL_ENTITY: "resolve_signal_entity",
        TaskKind.VERIFY_JOBPOSTING: "verify_jobposting",
        TaskKind.EXPAND_VIA_BACKLINKS: "expand_via_backlinks",
        TaskKind.FIRE_QUERY: "fire_query",
        TaskKind.RECOVERY_PROBE: "recovery_probe",
    }
    for member, expected_value in expected.items():
        assert member.value == expected_value


def test_task_kind_has_exactly_eight_members() -> None:
    """§3.1 freezes the count at eight."""
    assert len(TaskKind) == 8


def test_task_ref_ids_returns_flat_mapping() -> None:
    """``ref_ids()`` emits the flat dict used by audit-log binding."""
    target = uuid4()
    task = Task(
        priority=1.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.FIRE_QUERY,
        target_id=target,
    )
    assert task.ref_ids() == {
        "kind": "fire_query",
        "target_id": str(target),
    }


def test_task_ref_ids_uses_string_value_for_each_kind() -> None:
    """``ref_ids()['kind']`` is the string form, not the enum repr."""
    target = uuid4()
    for kind in TaskKind:
        task = Task(
            priority=0.5,
            due_ts=datetime.now(tz=UTC),
            kind=kind,
            target_id=target,
        )
        refs = task.ref_ids()
        assert refs["kind"] == kind.value
        assert refs["target_id"] == str(target)
