"""Focused tests for cross-process settings persistence."""

import json
import multiprocessing
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from Settings.settings_manager import SettingsManager


@pytest.fixture(name='paths')
def persistence_paths(tmp_path):
    schema = tmp_path / 'schema.json'
    user = tmp_path / 'user.json'
    schema.write_text(json.dumps({'settings': {
        'fields': {
            'a': {'value': 0, 'type': 'int', 'min': 0, 'max': 100},
            'b': {'value': 0, 'type': 'int', 'min': 0, 'max': 100},
            'flag': {'value': False, 'type': 'bool'},
            'readonly': {'value': 'fixed', 'readonly': True},
            'tuple': {'value': [1, 2], 'type': 'tuple'},
        }
    }}), encoding='utf-8')
    return str(schema), str(user)


def _writer(schema, user, field, barrier):
    manager = SettingsManager(schema, user)
    barrier.wait(timeout=15)
    for value in range(1, 31):
        manager.set('fields.' + field, value)


def _conditional_writer(schema, user, value, barrier, results):
    manager = SettingsManager(schema, user)
    barrier.wait(timeout=15)
    results.put(manager.update_if_current('fields.a', value, 0))


def _join_processes(processes):
    for process in processes:
        process.join(timeout=30)
        if process.is_alive():
            process.terminate()
            process.join()
            pytest.fail('Settings writer timed out')
        assert process.exitcode == 0


def test_concurrent_process_writes_merge_and_initialize_lock(paths):
    ctx = multiprocessing.get_context('spawn')
    barrier = ctx.Barrier(2)
    processes = [ctx.Process(target=_writer, args=(*paths, field, barrier))
                 for field in ('a', 'b')]
    for process in processes:
        process.start()
    _join_processes(processes)
    with open(paths[1], encoding='utf-8') as f:
        assert json.load(f) == {'fields': {'a': 30, 'b': 30}}
    lock = os.path.join(os.path.dirname(paths[1]), '.user.json.lock')
    assert stat.S_IMODE(os.stat(lock).st_mode) == 0o600
    assert not [name for name in os.listdir(os.path.dirname(paths[1]))
                if name.startswith('.settings-')]


def test_only_one_process_can_compare_and_set_same_expected_value(paths):
    ctx = multiprocessing.get_context('spawn')
    barrier, results = ctx.Barrier(2), ctx.Queue()
    processes = [ctx.Process(target=_conditional_writer, args=(*paths, value, barrier, results))
                 for value in (1, 2)]
    for process in processes:
        process.start()
    _join_processes(processes)
    assert sorted([results.get(timeout=5), results.get(timeout=5)]) == [False, True]
    assert SettingsManager(*paths).get('fields.a') in (1, 2)
    results.close()


def test_no_dirty_save_refreshes_without_replacing_newer_file(paths):
    stale, writer = SettingsManager(*paths), SettingsManager(*paths)
    writer.set('fields.a', 10)
    before = os.stat(paths[1])
    with open(paths[1], 'rb') as f:
        contents = f.read()
    stale.save_user_settings()
    after = os.stat(paths[1])
    with open(paths[1], 'rb') as f:
        assert f.read() == contents
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)
    assert stale.get('fields.a') == 10


def test_conditional_update_defaults_conflicts_and_pending_changes(paths):
    manager, other = SettingsManager(*paths), SettingsManager(*paths)
    manager.set('fields.b', 8, save=False)
    assert manager.update_if_current('fields.a', 1, 0)
    assert manager.get('fields.b') == 8
    assert other.get('fields.a') == 0  # Reads are snapshots until explicitly reloaded.
    other.set('fields.a', 2)
    assert not manager.update_if_current('fields.a', 3, 1)
    assert manager.get('fields.a') == 2
    assert manager.get('fields.b') == 8
    manager.save_user_settings()
    reloaded = SettingsManager(*paths)
    assert reloaded.get('fields.a') == 2
    assert reloaded.get('fields.b') == 8


def test_conditional_update_same_path_staged_and_overlap(paths):
    manager = SettingsManager(*paths)
    manager.set('fields.a', 9, save=False)
    assert not manager.update_if_current('fields.a', 3, 1)
    assert manager.get('fields.a') == 9
    assert manager.update_if_current('fields.a', 3, 0)
    manager.save_user_settings()
    assert SettingsManager(*paths).get('fields.a') == 3
    manager.set('fields', {'a': 4}, save=False, allow_readonly=True)
    with pytest.raises(ValueError, match='overlap'):
        manager.update_if_current('fields.a', 5, 3)


def test_conditional_validation_and_json_comparison(paths):
    manager = SettingsManager(*paths)
    assert not manager.update_if_current('fields.flag', True, 0)
    assert manager.update_if_current('fields.tuple', (3, 4), (1, 2))
    assert manager.update_if_current('fields.tuple', [5, 6], [3, 4])
    with pytest.raises(ValueError):
        manager.update_if_current('fields.a', 101, 0)
    with pytest.raises(TypeError):
        manager.update_if_current('fields.a', 'bad', 0)
    with pytest.raises(ValueError, match='read-only'):
        manager.update_if_current('fields.readonly', 'new', 'fixed')
    with pytest.raises(KeyError):
        manager.update_if_current('fields.missing', 1, None)
    with pytest.raises(KeyError):
        manager.update_if_current('fields', {}, {})


def test_permissions_and_failed_serialization_preserve_file_and_dirty(paths):
    manager = SettingsManager(*paths)
    manager.set('fields.a', 1)
    os.chmod(paths[1], 0o640)
    before = os.stat(paths[1])
    with open(paths[1], 'rb') as f:
        data = f.read()
    invalid_value = object()
    manager.set('custom', invalid_value, save=False)
    with pytest.raises(TypeError):
        manager.save_user_settings()
    with open(paths[1], 'rb') as f:
        assert f.read() == data
    assert manager.get('custom') is invalid_value
    manager.set('custom', 'ok')
    after = os.stat(paths[1])
    assert (after.st_uid, after.st_gid, stat.S_IMODE(after.st_mode)) == (
        before.st_uid, before.st_gid, 0o640)
    assert not [name for name in os.listdir(os.path.dirname(paths[1]))
                if name.startswith('.settings-')]


@pytest.mark.parametrize('bad_json', ['{', '[]'])
def test_corrupt_disk_is_not_overwritten(paths, bad_json):
    manager = SettingsManager(*paths)
    with open(paths[1], 'w', encoding='utf-8') as f:
        f.write(bad_json)
    manager.set('fields.a', 7, save=False)
    with pytest.raises(ValueError):
        manager.save_user_settings()
    with pytest.raises(ValueError):
        manager.update_if_current('fields.a', 8, 0)
    with open(paths[1], encoding='utf-8') as f:
        assert f.read() == bad_json
    assert manager.get('fields.a') == 7


def test_symlink_lock_is_not_followed_or_chmodded(paths, tmp_path):
    unrelated = tmp_path / 'unrelated'
    unrelated.write_text('leave me alone', encoding='utf-8')
    unrelated.chmod(0o644)
    (tmp_path / '.user.json.lock').symlink_to(unrelated)
    manager = SettingsManager(*paths)
    with pytest.raises(OSError):
        manager.set('fields.a', 1)
    assert unrelated.read_text(encoding='utf-8') == 'leave me alone'
    assert stat.S_IMODE(unrelated.stat().st_mode) == 0o644


def test_symlink_settings_is_not_replaced_or_chmodded(paths, tmp_path):
    unrelated = tmp_path / 'unrelated'
    unrelated.write_text('{}', encoding='utf-8')
    unrelated.chmod(0o644)
    os.symlink(unrelated, paths[1])
    manager = SettingsManager(*paths)
    with pytest.raises(ValueError, match='not a regular file'):
        manager.set('fields.a', 1)
    assert unrelated.read_text(encoding='utf-8') == '{}'
    assert stat.S_IMODE(unrelated.stat().st_mode) == 0o644
    assert os.path.islink(paths[1])


def test_existing_lock_is_not_chmodded(paths, tmp_path):
    lock = tmp_path / '.user.json.lock'
    lock.touch(mode=0o644)
    lock.chmod(0o644)
    SettingsManager(*paths).set('fields.a', 1)
    assert stat.S_IMODE(lock.stat().st_mode) == 0o644


def test_root_lock_creation_assigns_directory_owner_before_publishing(paths, tmp_path, monkeypatch):
    calls = []
    real_fchown = os.fchown
    real_link = os.link

    def record_chown(fd, uid, gid):
        calls.append(('chown', uid, gid))
        real_fchown(fd, uid, gid)

    def record_link(source, destination):
        calls.append(('link',))
        real_link(source, destination)

    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setattr(os, 'fchown', record_chown)
    monkeypatch.setattr(os, 'link', record_link)
    manager = SettingsManager(*paths)
    manager.set('fields.a', 1)
    directory = tmp_path.stat()
    assert calls[:2] == [('chown', directory.st_uid, directory.st_gid), ('link',)]
    lock = (tmp_path / '.user.json.lock').stat()
    settings = os.stat(paths[1])
    assert (lock.st_uid, lock.st_gid, stat.S_IMODE(lock.st_mode)) == (
        directory.st_uid, directory.st_gid, 0o600)
    assert (settings.st_uid, settings.st_gid, stat.S_IMODE(settings.st_mode)) == (
        directory.st_uid, directory.st_gid, 0o600)
    manager.set('fields.b', 2)
    assert (tmp_path / '.user.json.lock').stat().st_ino == lock.st_ino


def test_replace_failure_retains_dirty_state_and_removes_temp(paths, monkeypatch):
    manager = SettingsManager(*paths)
    manager.set('fields.a', 1)
    manager.set('fields.a', 2, save=False)
    original_replace = os.replace

    def fail_replace(*args):
        raise OSError('simulated replacement failure')

    monkeypatch.setattr(os, 'replace', fail_replace)
    with pytest.raises(OSError, match='simulated'):
        manager.save_user_settings()
    assert SettingsManager(*paths).get('fields.a') == 1
    assert manager.get('fields.a') == 2
    assert not [name for name in os.listdir(os.path.dirname(paths[1]))
                if name.startswith('.settings-')]
    monkeypatch.setattr(os, 'replace', original_replace)
    manager.save_user_settings()
    assert SettingsManager(*paths).get('fields.a') == 2


def test_shared_instance_thread_updates_do_not_lose_staged_fields(paths):
    manager = SettingsManager(*paths)
    barrier = threading.Barrier(2)

    def update(field):
        barrier.wait(timeout=10)
        for value in range(1, 31):
            manager.set('fields.' + field, value)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(update, ('a', 'b')))
    reloaded = SettingsManager(*paths)
    assert reloaded.get('fields.a') == 30
    assert reloaded.get('fields.b') == 30