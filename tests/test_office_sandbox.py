"""LibreOffice runs with only its installation and the request's folder in reach."""

import os
import shutil
import subprocess

import pytest

from app.services import pdf_tools
from tests.test_convert import _minimal_docx, _minimal_png

pytestmark = pytest.mark.skipif(
    shutil.which("soffice") is None, reason="soffice (LibreOffice) not installed"
)


def _run(folder, *command, launcher=None):
    line = pdf_tools._in_office_sandbox(str(folder), list(command))
    if launcher:
        line[2] = str(launcher)
    return subprocess.run(line, capture_output=True, text=True, timeout=30)


@pytest.fixture
def request_folder(tmp_path):
    folder = tmp_path / "request"
    folder.mkdir()
    (folder / "own.txt").write_text("own")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "file.txt").write_text("other")
    return folder


def test_the_request_folder_and_the_fonts_can_be_used(request_folder):
    assert _run(request_folder, "cat", f"{request_folder}/own.txt").stdout == "own"
    _run(request_folder, "cp", f"{request_folder}/own.txt", f"{request_folder}/new.txt")
    assert (request_folder / "new.txt").read_text() == "own"
    assert _run(request_folder, "ls", "/usr/share/fonts").stdout


@pytest.mark.parametrize(
    "path", ["{other}/file.txt", pdf_tools.__file__, "/etc/passwd", "/proc/self/status"]
)
def test_other_files_cannot_be_read(request_folder, path):
    path = path.format(other=request_folder.parent / "other")
    assert subprocess.run(["cat", path], capture_output=True).returncode == 0
    result = _run(request_folder, "cat", path)
    assert (result.returncode, result.stdout) == (1, "")
    assert "Permission denied" in result.stderr


def test_other_folders_cannot_be_listed_or_written(request_folder):
    other = request_folder.parent / "other"
    for folder in (other, "/tmp", "/proc"):
        assert "Permission denied" in _run(request_folder, "ls", str(folder)).stderr
    assert "Permission denied" in _run(request_folder, "touch", f"{other}/new.txt").stderr


@pytest.mark.parametrize("family", ["PF_INET", "PF_INET6"])
def test_the_network_cannot_be_used(request_folder, family):
    script = f"use Socket qw(:DEFAULT PF_INET6); socket(S, {family}, SOCK_STREAM, 0) or die $!"
    assert subprocess.run(["perl", "-e", script], capture_output=True).returncode == 0
    assert "Permission denied" in _run(request_folder, "perl", "-e", script).stderr


def test_only_what_the_command_needs_is_passed_on(request_folder, monkeypatch):
    monkeypatch.setenv("SOME_SETTING", "value")
    names = {line.partition("=")[0] for line in _run(request_folder, "env").stdout.splitlines()}
    assert "PATH" in names and "HOME" in names
    assert names <= {"PATH", "LANG", "LC_ALL", "TMPDIR", "HOME"}


@pytest.mark.parametrize("missing", ["_limit_files(folder)", "_limit_sockets()"])
def test_the_command_does_not_run_without_a_limit(request_folder, missing):
    source = pdf_tools._OFFICE_SANDBOX.read_text()
    assert source.count(f"        {missing}\n") == 1
    launcher = request_folder.parent / "launcher.py"
    launcher.write_text(source.replace(f"        {missing}\n", ""))
    result = _run(request_folder, "touch", f"{request_folder}/ran", launcher=launcher)
    assert result.returncode == os.EX_UNAVAILABLE
    assert not (request_folder / "ran").exists()


def test_convert_runs_in_the_sandbox(monkeypatch):
    commands = []
    run = pdf_tools._run_command

    def record(command, **kwargs):
        commands.append((command, kwargs["tmpdir"]))
        return run(command, **kwargs)

    monkeypatch.setattr(pdf_tools, "_run_command", record)
    assert pdf_tools.convert_to_pdf(_minimal_docx(), None, "x.docx").startswith(b"%PDF-")
    [(command, folder)] = commands
    assert command[:5] == pdf_tools._in_office_sandbox(folder, ["soffice"])


def test_without_the_sandbox_only_office_files_are_refused(client, monkeypatch, tmp_path):
    pdf_tools.check_office.cache_clear()
    launcher = tmp_path / "launcher.py"
    launcher.write_text("import os, sys; sys.exit(os.EX_UNAVAILABLE)")
    with monkeypatch.context() as patch:
        patch.setattr(pdf_tools, "_OFFICE_SANDBOX", launcher)
        for refused in (
            client.get("/v2/health/office"),
            client.post("/v2/convert", files={"file": ("x.docx", _minimal_docx())}),
        ):
            assert refused.status_code == 503
            assert refused.json()["error"]["code"] == "tool_unavailable"
        assert client.get("/v2/health").status_code == 200
        picture = client.post("/v2/convert", files={"file": ("x.png", _minimal_png())})
        assert picture.status_code == 200
    assert client.get("/v2/health/office").json() == {"status": "ok"}


def test_the_office_check_converts_once(client, monkeypatch):
    pdf_tools.check_office.cache_clear()
    assert client.get("/v2/health/office").status_code == 200
    monkeypatch.setattr(pdf_tools, "_run_command", None)
    assert client.get("/v2/health/office").status_code == 200


def test_the_office_check_ignores_the_cancel_header(client, monkeypatch):
    pdf_tools.check_office.cache_clear()
    asked = []
    monkeypatch.setattr(pdf_tools, "_cancel_check_allowed", asked.append)
    address = {"X-Cancel-Check": "https://example.com/x"}
    assert client.get("/v2/health/office", headers=address).status_code == 200
    assert asked == []
    document = {"file": ("x.docx", _minimal_docx())}
    assert client.post("/v2/convert", files=document, headers=address).status_code == 200
    assert asked == ["https://example.com/x"]
