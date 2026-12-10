"""Real-store concurrency: verification and partial saves cannot overwrite each other."""

from __future__ import annotations

import multiprocessing
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from domain.llm import (
    LlmSettingsPatch,
    LlmSettingsStore,
    UnsafeLlmPath,
    configured_api_key,
    model_configuration_verified,
)


def _initial(store, user):
    return store.write(
        user,
        LlmSettingsPatch(
            provider="huggingface", model="org/model:novita", api_key="synthetic-old-key"
        ),
    )


def test_verification_and_save_are_serialized_across_store_instances(tmp_path, monkeypatch):
    user = uuid4()
    verifier, writer = LlmSettingsStore(tmp_path), LlmSettingsStore(tmp_path)
    tested = _initial(verifier, user)
    before_write, release = threading.Event(), threading.Event()
    save_started, save_finished = threading.Event(), threading.Event()
    original = verifier._atomic_write

    def paused_write(identifier, document):
        before_write.set()
        assert release.wait(10), "test did not release verification"
        original(identifier, document)

    monkeypatch.setattr(verifier, "_atomic_write", paused_write)

    def save_new_route():
        save_started.set()
        try:
            return writer.write(
                user,
                LlmSettingsPatch(
                    provider="openai_compatible",
                    model="new-model",
                    custom_base_url="https://second.example/v1",
                    api_key="synthetic-new-key",
                ),
            )
        finally:
            save_finished.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        verification = pool.submit(verifier.mark_verified, user, tested)
        try:
            assert before_write.wait(10)
            save = pool.submit(save_new_route)
            assert save_started.wait(10)
            finished_before_release = save_finished.wait(0.2)
        finally:
            release.set()
        verification.result(timeout=10)
        updated = save.result(timeout=10)

    current = writer.read(user)
    assert current == updated
    assert current.provider == "openai_compatible"
    assert configured_api_key(current) == "synthetic-new-key"
    assert current.api_keys["huggingface"] == "synthetic-old-key"
    assert not model_configuration_verified(current)
    assert not finished_before_release
    lock = tmp_path / str(user) / ".llm.lock"
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600


def _save_in_worker(root, user, patch, entered, finished, paused=None, release=None):
    store = LlmSettingsStore(Path(root))
    if paused is not None:
        original = store._atomic_write

        def paused_write(identifier, document):
            paused.set()
            assert release.wait(10), "test did not release settings write"
            original(identifier, document)

        store._atomic_write = paused_write
    entered.set()
    try:
        store.write(UUID(user), LlmSettingsPatch(**patch))
    finally:
        finished.set()


def test_partial_saves_from_separate_processes_preserve_both_changes(tmp_path):
    # The server already uses POSIX flock; fork avoids importing the application
    # again and proves this is not just a per-instance or per-thread mutex.
    context = multiprocessing.get_context("fork")
    user, store = uuid4(), LlmSettingsStore(tmp_path)
    _initial(store, user)
    first_entered, first_finished = context.Event(), context.Event()
    second_entered, second_finished = context.Event(), context.Event()
    paused, release = context.Event(), context.Event()
    first = context.Process(
        target=_save_in_worker,
        args=(
            str(tmp_path),
            str(user),
            {"num_ctx": 16384},
            first_entered,
            first_finished,
            paused,
            release,
        ),
    )
    second = context.Process(
        target=_save_in_worker,
        args=(
            str(tmp_path),
            str(user),
            {"model": "org/changed:novita"},
            second_entered,
            second_finished,
        ),
    )
    first.start()
    try:
        assert paused.wait(10)
        second.start()
        assert second_entered.wait(10)
        finished_before_release = second_finished.wait(0.2)
        release.set()
        first.join(timeout=10)
        second.join(timeout=10)
        assert first.exitcode == second.exitcode == 0
    finally:
        release.set()
        for process in (first, second):
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=5)

    current = store.read(user)
    assert current.model == "org/changed:novita"
    assert current.num_ctx == 16384
    assert configured_api_key(current) == "synthetic-old-key"
    assert not finished_before_release


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory"])
def test_settings_lock_refuses_non_regular_paths(tmp_path, kind):
    user, store = uuid4(), LlmSettingsStore(tmp_path)
    directory = tmp_path / str(user)
    directory.mkdir()
    lock = directory / ".llm.lock"
    outside = tmp_path / "untouched"
    outside.write_text("unchanged")
    if kind == "symlink":
        lock.symlink_to(outside)
    elif kind == "fifo":
        os.mkfifo(lock)
    else:
        lock.mkdir()
    with pytest.raises(UnsafeLlmPath):
        _initial(store, user)
    assert outside.read_text() == "unchanged"
    assert not (directory / "llm.json").exists()
