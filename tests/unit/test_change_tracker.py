"""Shared GUI/MQTT tracking and restart coordination."""

import json
import multiprocessing
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from Settings import change_tracker as tracker


@pytest.fixture
def tracking_files(tmp_path, monkeypatch):
    for name, filename in (
        ("PENDING_CHANGES_FILE", "pending.json"),
        ("PENDING_CHANGES_LOCK_FILE", "pending.lock"),
        ("RESTART_REQUEST_FILE", "restart.txt"),
        ("RESTART_REQUEST_LOCK_FILE", "restart.lock"),
    ):
        monkeypatch.setattr(tracker, name, str(tmp_path / filename))
    return tmp_path


def test_restart_consumer_waits_until_pending_snapshot_is_cleared(tracking_files, monkeypatch):
    tracker.track_changes({"Mode": "Stream"})
    entered, attempted, consumed = threading.Event(), threading.Event(), threading.Event()
    original = os.replace

    def replace_and_start_consumer(source, target):
        original(source, target)
        if target == tracker.RESTART_REQUEST_FILE:
            entered.set()
            assert attempted.wait(5)
            assert not consumed.wait(0.05)

    def consume():
        assert entered.wait(5)
        attempted.set()
        with tracker._lock(tracker.RESTART_REQUEST_LOCK_FILE, exclusive=True):
            assert not (tracking_files / "pending.json").exists()
            (tracking_files / "restart.txt").unlink()
            consumed.set()

    monkeypatch.setattr(tracker.os, "replace", replace_and_start_consumer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(consume)
        tracker.request_restart()
        future.result(timeout=5)
    assert consumed.is_set()


def test_pending_rejects_malformed_entries(tracking_files):
    (tracking_files / "pending.json").write_text(json.dumps({"Mode": "Stream"}))
    with pytest.raises(ValueError, match="Invalid pending changes"):
        tracker.load_pending()


def test_root_publish_assigns_pi_ownership_before_atomic_replace(tracking_files, monkeypatch):
    owner_calls = []
    monkeypatch.setattr(tracker.os, "geteuid", lambda: 0)
    monkeypatch.setattr(tracker.pwd, "getpwnam",
                        lambda name: SimpleNamespace(pw_uid=1234, pw_gid=1234) if name == "pi" else None)
    monkeypatch.setattr(tracker.os, "fchown",
                        lambda fd, uid, gid: owner_calls.append((os.readlink(f"/proc/self/fd/{fd}"), uid, gid)))
    original_replace = tracker.os.replace

    def replace(source, target):
        assert any(path == source and (uid, gid) == (1234, 1234)
                   for path, uid, gid in owner_calls)
        assert os.stat(source).st_mode & 0o777 == 0o600
        original_replace(source, target)

    monkeypatch.setattr(tracker.os, "replace", replace)
    tracker.initialize()
    tracker.track_changes({"Mode": "Stream"})
    tracker.request_restart()
    assert owner_calls and all((uid, gid) == (1234, 1234) for _, uid, gid in owner_calls)
    for filename in ("pending.lock", "restart.lock"):
        assert (tracking_files / filename).stat().st_mode & 0o777 == 0o644
    assert (tracking_files / "restart.txt").stat().st_mode & 0o777 == 0o600


def test_initialize_repairs_existing_files_without_replacing_lock_inodes(tracking_files, monkeypatch):
    for filename in ("pending.lock", "restart.lock", "pending.json", "restart.txt"):
        path = tracking_files / filename
        path.write_text("{}")
        path.chmod(0o644)
    inode = (tracking_files / "pending.lock").stat().st_ino
    calls = []
    monkeypatch.setattr(tracker.os, "geteuid", lambda: 0)
    monkeypatch.setattr(tracker, "_shared_owner", lambda: (1234, 1234))
    monkeypatch.setattr(tracker.os, "fchown", lambda fd, *_ids: calls.append(os.readlink(f"/proc/self/fd/{fd}")))
    tracker.initialize()
    assert set(calls) == {str(tracking_files / name) for name in
                          ("pending.lock", "restart.lock", "pending.json", "restart.txt")}
    assert (tracking_files / "pending.lock").stat().st_ino == inode
    assert (tracking_files / "pending.json").stat().st_mode & 0o777 == 0o600


def test_failed_pending_replace_preserves_previous_entries_and_cleans_temp_files(tracking_files, monkeypatch):
    tracker.track_changes({"Mode": "Cam"})
    before = tracker.load_pending()

    def fail(*_args):
        raise OSError("replace failed")

    monkeypatch.setattr(tracker.os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        tracker.track_changes({"Mode": "Stream"})
    assert tracker.load_pending() == before
    assert not list(tracking_files.glob(".cam-tracking-*"))


def _process_writer(directory, field, barrier):
    tracker.PENDING_CHANGES_FILE = os.path.join(directory, "pending.json")
    tracker.PENDING_CHANGES_LOCK_FILE = os.path.join(directory, "pending.lock")
    barrier.wait(timeout=10)
    for value in range(10):
        tracker.track_changes({field: value})


def test_independent_process_writers_merge_pending_changes(tracking_files):
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    processes = [context.Process(target=_process_writer, args=(str(tracking_files), field, barrier))
                 for field in ("Mode", "Cam.timeslot")]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(timeout=15)
            assert not process.is_alive(), "Tracking writer timed out"
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
    pending = tracker.load_pending()
    assert {field: entry["value"] for field, entry in pending.items()} == {
        "Mode": 9, "Cam.timeslot": 9,
    }
