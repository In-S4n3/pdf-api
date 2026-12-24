"""A tool gets the few variables it needs, never the service's own (its API key)."""

import os

import pytest

from app.services import pdf_tools
from tests.test_audit_fixes import _scan

NEEDED = {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR"}


@pytest.fixture
def service_settings(monkeypatch):
    monkeypatch.setenv("API_KEY", "service-key")
    monkeypatch.setenv("API_KEY_NEXT", "next-key")
    monkeypatch.setenv("SOME_SETTING", "added-later")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    monkeypatch.setenv("HOME", "/home/app")


def test_a_tool_gets_only_what_it_needs(tmp_path, service_settings):
    out = pdf_tools._spawn(["env"], timeout=30, tmpdir=str(tmp_path)).stdout
    given = dict(line.split("=", 1) for line in out.splitlines())
    kept = {name: os.environ[name] for name in NEEDED if name in os.environ}
    assert {"PATH", "HOME", "LC_ALL"} <= kept.keys()
    assert given == {**kept, "TMPDIR": str(tmp_path)}


def test_the_ocr_route_hides_the_key_from_the_tool(client, service_settings, monkeypatch, tmp_path):
    """Through the real route, with a tool that writes down what it was given."""
    fake = tmp_path / "ocrmypdf"
    fake.write_text('#!/bin/sh\nenv > "$(dirname "$0")/given"\nexit 1\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    client.post(
        "/v2/ocr",
        files={"file": ("a.pdf", _scan(["Annual accounts"]), "application/pdf")},
        headers={"X-API-Key": "service-key"},
    )
    given = (tmp_path / "given").read_text()
    assert "PATH=" in given
    for value in ("service-key", "next-key", "added-later"):
        assert value not in given
