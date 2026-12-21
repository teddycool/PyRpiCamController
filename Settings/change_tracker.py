"""Shared pending settings and restart-request tracking."""

import fcntl
import json
import os
import pwd
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager


PENDING_CHANGES_FILE = "/tmp/webgui_pending_changes.json"
PENDING_CHANGES_LOCK_FILE = "/tmp/webgui_pending_changes.lock"
RESTART_REQUEST_FILE = "/tmp/cam_reload_settings.txt"
RESTART_REQUEST_LOCK_FILE = "/tmp/cam_reload_settings.lock"


def _shared_owner():
    if os.geteuid() == 0:
        account = pwd.getpwnam("pi")
        return account.pw_uid, account.pw_gid
    return os.geteuid(), os.getegid()


def _set_permissions(fd, mode):
    if os.geteuid() == 0:
        os.fchown(fd, *_shared_owner())
    os.fchmod(fd, mode)


def _repair_existing(path, mode):
    """Root repairs legacy files so pi can replace/unlink them in sticky /tmp."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Tracking file is not a regular file")
        if os.geteuid() == 0:
            _set_permissions(fd, mode)
    finally:
        os.close(fd)


@contextmanager
def _lock(lock_file: str, exclusive: bool = False):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        fd = os.open(lock_file, flags)
    except FileNotFoundError:
        temp_fd, temp_path = tempfile.mkstemp(prefix=".cam-tracking-lock-", dir=os.path.dirname(lock_file))
        try:
            _set_permissions(temp_fd, 0o644)
            try:
                os.link(temp_path, lock_file)
            except FileExistsError:
                pass
        finally:
            os.close(temp_fd)
            os.unlink(temp_path)
        fd = os.open(lock_file, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Tracking lock is not a regular file")
        if os.geteuid() == 0:
            _set_permissions(fd, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _sync_directory(path):
    fd = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_atomic(path, content):
    try:
        _repair_existing(path, 0o600)
    except FileNotFoundError:
        pass
    fd, temp_path = tempfile.mkstemp(prefix=".cam-tracking-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _set_permissions(handle.fileno(), 0o600)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        _sync_directory(path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def initialize():
    """Prepare/repair shared files before the root-run camera starts work."""
    for lock_file, data_file in (
        (RESTART_REQUEST_LOCK_FILE, RESTART_REQUEST_FILE),
        (PENDING_CHANGES_LOCK_FILE, PENDING_CHANGES_FILE),
    ):
        with _lock(lock_file, exclusive=True):
            try:
                _repair_existing(data_file, 0o600)
            except FileNotFoundError:
                pass


def _read_pending_unlocked():
    try:
        with open(PENDING_CHANGES_FILE, "r", encoding="utf-8") as handle:
            pending = json.load(handle)
    except FileNotFoundError:
        return {}
    if not isinstance(pending, dict) or any(
        not isinstance(entry, dict) or "value" not in entry for entry in pending.values()
    ):
        raise ValueError("Invalid pending changes")
    return pending


def _write_pending_unlocked(pending):
    _write_atomic(PENDING_CHANGES_FILE, json.dumps(pending, allow_nan=False))


def load_pending():
    with _lock(PENDING_CHANGES_LOCK_FILE):
        return _read_pending_unlocked()


def track_changes(changes):
    if not changes:
        return
    with _lock(PENDING_CHANGES_LOCK_FILE, exclusive=True):
        pending = _read_pending_unlocked()
        timestamp = time.time()
        for field, value in changes.items():
            pending[field] = {"value": value, "timestamp": timestamp, "revision": uuid.uuid4().hex}
        _write_pending_unlocked(pending)


def clear_pending_snapshot(snapshot):
    """Only clear entries whose revisions still match the requested snapshot."""
    with _lock(PENDING_CHANGES_LOCK_FILE, exclusive=True):
        pending = _read_pending_unlocked()
        for field, entry in snapshot.items():
            if pending.get(field) == entry:
                del pending[field]
        if pending:
            _write_pending_unlocked(pending)
        else:
            _remove(PENDING_CHANGES_FILE)


def _remove(path):
    try:
        _repair_existing(path, 0o600)
        os.unlink(path)
    except FileNotFoundError:
        return
    _sync_directory(path)


def clear_pending():
    with _lock(PENDING_CHANGES_LOCK_FILE, exclusive=True):
        _remove(PENDING_CHANGES_FILE)


def restart_pending():
    with _lock(RESTART_REQUEST_LOCK_FILE, exclusive=False):
        return os.path.exists(RESTART_REQUEST_FILE)


def _write_restart_unlocked():
    _write_atomic(RESTART_REQUEST_FILE, "restart_service\n")


def request_restart(snapshot=None):
    """Queue/coalesce a restart; keep the consumer blocked until tracking clears."""
    if snapshot is None:
        snapshot = load_pending()
    with _lock(RESTART_REQUEST_LOCK_FILE, exclusive=True):
        coalesced = os.path.exists(RESTART_REQUEST_FILE)
        if not coalesced:
            _write_restart_unlocked()
        clear_pending_snapshot(snapshot)
        return coalesced


def consume_restart():
    """Consume once under the same lock used by both command producers."""
    with _lock(RESTART_REQUEST_LOCK_FILE, exclusive=True):
        try:
            with open(RESTART_REQUEST_FILE, "r", encoding="utf-8") as handle:
                request = handle.read().strip()
        except FileNotFoundError:
            return None
        _remove(RESTART_REQUEST_FILE)
        return request
