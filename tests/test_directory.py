from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from insight_agent.directory import Directory, TTL_SECONDS
from insight_agent.store import Problem


def test_only_issued_sessions_authenticate_and_expire(tmp_path, monkeypatch):
    directory = Directory(tmp_path)
    with pytest.raises(Problem, match="directory_unavailable"):
        directory.accounts()
    assert not directory.path.exists()
    key = directory.grant("ada", "it", "reader")
    with pytest.raises(Problem, match="sign_in_required"):
        directory.resolve(key)
    with pytest.raises(Problem, match="sign_in_required"):
        directory.login("x" * 43)
    monkeypatch.setattr("insight_agent.directory.time.time", lambda: 100)
    first = directory.login(key)
    second = directory.login(key)
    assert Directory(tmp_path).resolve(first).public() == dict(
        username="ada", department="it", role="reader"
    )
    assert all(
        token.encode() not in directory.path.read_bytes()
        for token in (first, second, key)
    )
    directory.logout(first)
    with pytest.raises(Problem, match="sign_in_required"):
        directory.resolve(first)
    assert directory.resolve(second).username == "ada"
    monkeypatch.setattr("insight_agent.directory.time.time", lambda: 100 + TTL_SECONDS)
    with pytest.raises(Problem, match="sign_in_required"):
        directory.resolve(second)


def test_replacement_and_revocation_invalidate_old_sessions(tmp_path):
    directory = Directory(tmp_path)
    key = directory.grant("ada", "it", "editor")
    first = directory.login(key)
    original = directory.resolve(first)
    with pytest.raises(Problem, match="account_exists"):
        directory.grant("ada", "hr", "reader")
    new = directory.grant("ada", "it", "reader", replace=True)
    second = directory.login(new)
    changed = directory.resolve(second)
    assert changed.workspace == original.workspace and not changed.editor
    with pytest.raises(Problem, match="sign_in_required"):
        directory.login(key)
    with pytest.raises(Problem, match="sign_in_required"):
        directory.resolve(first)
    with pytest.raises(Problem, match="membership_changed"):
        with directory.current(original):
            pytest.fail("Old membership admitted")
    moved = directory.grant("ada", "hr", "reader", replace=True)
    current = directory.resolve(directory.login(moved))
    assert current.workspace != original.workspace
    directory.revoke("ada")
    directory.revoke("ada")
    assert directory.accounts()[0]["enabled"] == 0
    with pytest.raises(Problem, match="sign_in_required"):
        directory.login(moved)
    issued = directory.grant("ada", "hr", "reader", replace=True)
    assert directory.resolve(directory.login(issued)).workspace != current.workspace


def test_names_and_roles_are_closed(tmp_path):
    directory = Directory(tmp_path)
    for args in [
        ("ada", "../hr", "reader"),
        ("ada", "IT", "reader"),
        ("ada", "it", "admin"),
        ("", "it", "reader"),
    ]:
        with pytest.raises(Problem):
            directory.grant(*args)
    assert not directory.path.exists()


def test_concurrent_grants_do_not_overwrite(tmp_path):
    directory = Directory(tmp_path)
    barrier = Barrier(2)

    def create():
        barrier.wait(timeout=10)
        try:
            return directory.grant("ada", "it", "reader")
        except Problem as exc:
            assert exc.code == "account_exists"

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(create) for _ in range(2)]
        keys = [key for f in futures if (key := f.result())]
    assert len(keys) == 1
    assert directory.resolve(directory.login(keys[0])).department == "it"
