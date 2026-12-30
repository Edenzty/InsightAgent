from contextlib import redirect_stdout
from io import StringIO
import sys

import pytest
from fastapi.testclient import TestClient

from insight_agent import team_cli
from insight_agent.__main__ import main
from insight_agent.app import create_app
from insight_agent.directory import Directory
from insight_agent.store import Problem


def test_cli_manages_members_and_does_not_display_existing_keys(tmp_path, monkeypatch):
    def cli(*args):
        monkeypatch.setattr(
            sys, "argv", ["insight_agent", "team", "--root", str(tmp_path), *args]
        )
        out = StringIO()
        with redirect_stdout(out):
            main()
        return out.getvalue()

    with pytest.raises(SystemExit, match="账号库"):
        cli("serve")
    assert not (tmp_path / "directory.sqlite3").exists()
    key = cli("grant", "ada", "it").split()[-1]
    directory = Directory(tmp_path)
    token = directory.login(key)
    assert key not in cli("list") and "reader" in cli("list")
    with pytest.raises(SystemExit, match="已存在"):
        cli("grant", "ada", "it")
    newkey = cli("grant", "ada", "ops", "--role", "editor", "--replace").split()[-1]
    assert newkey != key and directory.resolve(directory.login(newkey)).editor
    with pytest.raises(Problem, match="sign_in_required"):
        directory.resolve(token)
    cli("revoke", "ada")
    assert "已停用" in cli("list")


def test_demo_uses_only_temporary_storage(tmp_path, monkeypatch):
    observed = []

    def simulate(directory, args):
        observed.append(directory.root)
        assert args.port == 8783 and directory.root != tmp_path
        assert len(directory.accounts()) == 3
        with TestClient(create_app(team_root=directory.root)) as client:
            assert client.get("/api/config").status_code == 401

    monkeypatch.setattr(team_cli, "serve", simulate)
    monkeypatch.setattr(
        sys, "argv", ["insight_agent", "team", "--root", str(tmp_path), "demo"]
    )
    with redirect_stdout(StringIO()):
        main()
    assert len(observed) == 1 and not observed[0].exists()
    assert not (tmp_path / "directory.sqlite3").exists()
