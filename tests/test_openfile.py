"""Open in Folio (minuit-zfv): who may ask, what Folio is asked, and how its answer is read."""

import html
import json
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from test_files import with_file
from test_pages import ROLES, client  # noqa: F401  (a fixture)
from test_readers import ALICE, ANONYMOUS
from test_readers import client as readers_client  # noqa: F401  (a fixture)
from test_registry import write

from minuit import openfile, process
from minuit.files import NamedFile, find_file
from minuit.openfile import KEY_HEADER, find_program, read_answer, request_line
from minuit.registry import Folio, RegistryError, load_config

PAGE = f"/p/syn/issues/{ROLES['A2']}"
ORIGIN = {"Origin": "http://127.0.0.1"}


@pytest.fixture
def asked(monkeypatch):
    """The requests Folio would have got. `answer` is what it says back."""
    calls = []

    def run(cmd, *, input, timeout_s):
        calls.append((cmd, input))
        return subprocess.CompletedProcess(cmd, 0, calls_answer[0], b"")

    calls_answer = [b'{"type":"file.asked","protocol":1}\r\n']
    monkeypatch.setattr(openfile.process, "run", run)
    monkeypatch.setattr(openfile, "find_program", lambda settings: Path("folio"))
    run.calls, run.answer = calls, calls_answer
    return run


def turn_on(c, slug="syn"):
    """The setting and proxy_port on, and an issue that names a file."""
    c.app.state.proxy_port = 8766
    c.app.state.config = replace(c.app.state.config, folio=Folio(ask_to_open=True))
    return with_file(c, slug)


def button(c, page=PAGE) -> tuple[str, dict]:
    found = re.search(r'data-open="([^"]+)" data-key-for="([^"]+)"', c.get(page).text)
    assert found, "no button"
    return html.unescape(found[1]), {KEY_HEADER: found[2], **ORIGIN}


def test_a_click_asks_folio(client, asked):  # noqa: F811
    path = turn_on(client)
    url, headers = button(client)
    answer = client.post(url, headers={**headers, "Sec-Fetch-Site": "same-origin"}).json()
    assert answer == {"asked": True, "message": openfile.ASKED} and "pened" not in answer["message"]
    (cmd, line), = asked.calls
    assert cmd == ["folio", "--ask-open"]  # nothing of the request is on the command line
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert json.loads(line) == {"type": "file.askOpen", "protocol": 1, "client": "Minuit",
                                "project": str(path.parent), "path": "plan.md"}


def test_the_button_needs_the_setting_and_the_proxy_port(client, asked):  # noqa: F811
    turn_on(client)
    url, headers = button(client)
    state, on = client.app.state, client.app.state.config

    def off():
        text = client.get(PAGE).text
        return "data-copy=" in text and "data-open=" not in text and client.post(url, headers=headers).status_code == 404

    state.config = replace(on, folio=Folio())
    assert off()
    state.config, state.proxy_port = on, None
    assert off()
    state.proxy_port = 8766
    assert not off()
    asked.calls.clear()
    m = state.monitors["syn"]
    m.project = replace(m.project, remote="git+https://example.com/r.git")
    assert "data-open=" not in client.get(PAGE).text and client.post(url, headers=headers).status_code == 404
    assert asked.calls == []


@pytest.mark.parametrize("change", [
    {KEY_HEADER: None}, {KEY_HEADER: "0" * 64}, {KEY_HEADER: "é"},
    {"Origin": None}, {"Origin": "null"}, {"Origin": "http://localhost"}, {"Origin": "http://127.0.0.1:3000"},
    {"Origin": "https://127.0.0.1"}, {"Origin": "http://evil.example"},
    {"Host": "127.0.0.1:3000", "Origin": "http://127.0.0.1:3000"},  # not the port that was asked
    {"Host": "[::1]:3000", "Origin": "http://[::1]:3000"},
    {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "none"},
])
def test_only_a_page_of_minuits_own_may_ask(client, asked, change):  # noqa: F811
    turn_on(client)
    url, headers = button(client)
    sent = {k: v.encode() for k, v in {**headers, **change}.items() if v is not None}
    assert client.post(url, headers=sent).status_code == 403
    assert asked.calls == []
    assert client.post(url, headers=headers).status_code == 200  # the same click, unchanged


def test_other_host_names_for_this_computer_work(client, asked):  # noqa: F811
    turn_on(client)
    url, headers = button(client)
    for host in ("localhost", "[::1]:80", "127.0.0.1:80"):
        assert client.post(url, headers={**headers, "Host": host, "Origin": f"http://{host}"}).status_code == 200, host


def test_get_does_nothing(client, asked):  # noqa: F811
    turn_on(client)
    url, headers = button(client)
    assert client.get(url, headers=headers).status_code == 405
    assert asked.calls == []


def test_a_key_is_for_one_file_of_one_project_until_a_restart(client, asked):  # noqa: F811
    path = turn_on(client)
    (path.parent / "other.md").write_text("x", encoding="utf-8")
    url, headers = button(client)
    assert client.post(url.replace("plan.md", "other.md"), headers=headers).status_code == 403
    state = client.app.state
    state.monitors["twin"] = state.monitors["syn"]
    assert client.post(url.replace("/p/syn/", "/p/twin/"), headers=headers).status_code == 403
    state.opener = openfile.FileOpener()
    refused = client.post(url, headers=headers)
    assert refused.status_code == 403 and "Reload" in refused.json()["detail"]
    assert asked.calls == []


def test_nobody_elsewhere_may_ask_or_learns_that_it_is_on(readers_client, asked):  # noqa: F811
    c = readers_client
    turn_on(c, "open")
    page = f"/p/open/issues/{ROLES['A2']}"
    url, headers = button(c, page)
    for who in (ALICE, ANONYMOUS, {"X-Forwarded-For": "203.0.113.9"}, {"Cf-Ray": "1"}):
        assert c.post(url, headers={**headers, **who}).status_code == 404
        for path in (page, "/settings", "/tour", "/api/tour"):
            text = c.get(path, headers=who).text
            assert "data-open=" not in text and "olio" not in text, path
    assert asked.calls == []
    assert "Open in Folio" in c.get("/settings").text and "[folio]" in c.get("/api/tour").text


def test_a_file_that_is_gone_is_not_asked_for(client, asked):  # noqa: F811
    path = turn_on(client)
    url, headers = button(client)
    path.unlink()
    assert client.post(url, headers=headers).json() == {"asked": False, "message": "The file is no longer there."}
    assert asked.calls == []


def test_a_name_from_a_request_is_judged_like_one_from_an_issue(tmp_path):
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    assert find_file([tmp_path], "a.md") == NamedFile("a.md", str(tmp_path / "a.md"), str(tmp_path))
    for name in ("./a.md", "a.md:3", "..\\a.md", "../a.md", str(tmp_path / "a.md"), "\\\\server\\share\\a.md", "", "b.md"):
        assert find_file([tmp_path], name) is None, name


def test_a_second_click_while_one_is_asked_is_turned_away(client, asked):  # noqa: F811
    turn_on(client)
    url, headers = button(client)
    opener = client.app.state.opener
    client.portal.call(opener._asking.acquire)
    assert client.post(url, headers=headers).json() == {"asked": False, "message": openfile.REFUSALS["busy"]}
    opener._asking.release()
    assert asked.calls == []


@pytest.mark.parametrize("folder, root, project, path", [
    ("C:\\Dev\\App", "C:\\Dev\\App", "C:\\Dev\\App", "docs/a.md"),
    ("c:/dev/app/", "C:\\Dev\\App", "C:\\Dev\\App", "docs/a.md"),
    ("C:\\Dev\\App\\sub\\one", "C:\\Dev\\App", "C:\\Dev\\App", "sub/one/docs/a.md"),
    ("C:\\Dev\\App-tree", "C:\\Dev\\App", "C:\\Dev\\App-tree", "docs/a.md"),  # a linked worktree
    ("/home/me/app/sub", "/home/me/app", "/home/me/app", "sub/docs/a.md"),
    ("C:\\Dev\\App", "", "C:\\Dev\\App", "docs/a.md"),
])
def test_the_request_names_the_projects_root(folder, root, project, path):
    sent = json.loads(request_line(NamedFile("docs/a.md", "", folder), root))
    assert (sent["project"], sent["path"]) == (project, path)


def test_an_odd_name_stays_inside_the_line():
    line = request_line(NamedFile("é\u202e\ud800.md", "", "C:\\Dév"), "")
    assert line.count(b"\n") == 1 and json.loads(line)["path"] == "é\u202e\ud800.md"


@pytest.mark.parametrize("output, asked, says", [
    (b'{"type":"file.asked","protocol":1}\n', True, "Asked Folio"),
    (b'{"type":"file.refused","protocol":1,"code":"off"}', False, "Settings > Connections"),
    (b'{"type":"file.refused","protocol":1,"code":"notRunning"}', False, "isn't running"),
    (b'{"type":"file.refused","protocol":1,"code":"busy"}', False, "busy"),
    (b'{"type":"file.refused","protocol":1,"code":"invalid"}', False, "does not accept"),
    (b'{"type":"file.refused","protocol":1,"code":"new"}', False, "did not take"),
    (b'{"type":"file.refused","protocol":1,"code":["off"]}', False, "0.13"),
    (b'{"type":"file.asked","protocol":2}', False, "0.13"),
    (b'{"type":"file.asked","protocol":1}\n{"type":"file.asked","protocol":1}', False, "0.13"),
    (b"", False, "0.13"), (b"[]", False, "0.13"), (b"\xff", False, "0.13"), (b"unknown option", False, "0.13"),
])
def test_only_the_answer_line_counts(output, asked, says):
    result = read_answer(output)
    assert result[0] is asked and says in result[1]


def test_a_program_that_fails_or_hangs_is_no_yes(monkeypatch, tmp_path):
    file, ask = NamedFile("a.md", "", str(tmp_path)), openfile.FileOpener._ask
    assert ask(Folio(program=tmp_path / "gone.exe"), file, "") == (False, openfile.NOT_FOUND)
    program = tmp_path / "folio.exe"
    program.write_bytes(b"not a program")
    assert ask(Folio(program=program), file, "") == (False, openfile.NO_ANSWER)

    def hangs(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 8)

    monkeypatch.setattr(openfile.process, "run", hangs)
    assert ask(Folio(program=program), file, "") == (False, openfile.NO_ANSWER)


def test_the_program_is_never_taken_from_the_current_folder(monkeypatch, tmp_path):
    name = "folio.exe" if sys.platform == "win32" else "folio"
    here, there = tmp_path / "here", tmp_path / "there"
    for folder in (here, there):
        folder.mkdir()
        (folder / name).write_bytes(b"")
    monkeypatch.chdir(here)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("PATH", ".")
    assert find_program(Folio()) is None
    monkeypatch.setenv("PATH", str(there))
    assert find_program(Folio()) == there / name
    assert find_program(Folio(program=here / name)) == here / name


def test_input_reaches_the_program():
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    assert process.run([sys.executable, "-c", echo], input=b"a line\n", timeout_s=30).stdout.strip() == b"a line"
    # A program that ends without reading its input is not an error here.
    assert process.run([sys.executable, "-c", "print(1)"], input=b"x" * 100_000, timeout_s=30).returncode == 0


def test_the_settings(tmp_path):
    def load(text):
        return load_config(write(tmp_path, text)).folio

    assert load("") == Folio(ask_to_open=False, program=None)
    program = (tmp_path / "folio.exe").as_posix()
    assert load(f'[folio]\nask_to_open = true\nprogram = "{program}"') == Folio(True, Path(program))
    for wrong in ("folio = true", '[folio]\nask_to_open = "yes"', '[folio]\nprogram = "folio.exe"', "[folio]\nprogram = 1",
                  "[folio]\nopen = true"):
        with pytest.raises(RegistryError, match="folio"):
            load(wrong)


def test_settings_say_what_is_missing(client):  # noqa: F811
    assert "Open in Folio" not in client.get("/settings").text
    turn_on(client)
    assert "not offered yet" not in client.get("/settings").text
    client.app.state.proxy_port = None
    assert "not offered yet: it needs proxy_port" in client.get("/settings").text
