"""Copy path (minuit-wf1): which file names in an issue count, and who sees where they are."""

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_pages import ROLES, client  # noqa: F401  (a fixture)
from test_pages import snapshot as synthetic
from test_readers import ALICE
from test_readers import client as readers_client  # noqa: F401  (a fixture)

from minuit import files
from minuit.files import named_files, relative_name
from minuit.registry import ProjectProblem
from minuit.web import Web, without_folder


@pytest.mark.parametrize("word, name", [
    ("docs/design.md", "docs/design.md"),
    ("docs\\design.md", "docs/design.md"),
    ("./docs/design.md.", "docs/design.md"),
    ("docs/design.md:", "docs/design.md"),
    ("docs/design.md:120", "docs/design.md"),
    ("src/a.py:10-20", "src/a.py"),
    ("src/a.py:12:5", "src/a.py"),
    ("CLAUDE.md", "CLAUDE.md"),
    (".github/workflows/tests.yml", ".github/workflows/tests.yml"),
])
def test_names_that_count(word, name):
    assert relative_name(word) == name


@pytest.mark.parametrize("word", [
    "//server/share/x.md", "\\\\server\\share\\x.md", "\\\\?\\C:\\x.md", "\\\\.\\pipe\\x.md", "/etc/x.md", "C:\\x.md", "C:x.md",
    "https://example.com/x.md", "file:///x.md", "../x.md", "docs/../../x.md", "docs/..\\x.md", "docs//x.md", "~/x.md",
    "docs/NUL.md", "con.md", "COM1.md", "docs/x.md:stream", "docs./x.md", ".git/config.txt", ".beads/issues.jsonl",
    "docs/design", "1.2.2", "e.g", "", "...",
])
def test_names_that_do_not_reach_the_disk_or_match_nothing(word, tmp_path, monkeypatch):
    looked = []
    monkeypatch.setattr(files.os, "lstat", lambda p: looked.append(p) or (_ for _ in ()).throw(OSError()))
    assert named_files([tmp_path], [f"see {word} for more"]) == []
    if word != "e.g":  # written like a file, so it is looked up, inside the project
        assert looked == []


def test_files_are_found_once_in_the_order_named(tmp_path):
    (tmp_path / "docs").mkdir()
    for name in ("docs/a.md", "docs/b.md", "README.md"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / "docs" / "folder.md").mkdir()
    texts = ["Read `docs/b.md` and [a](docs/a.md#part), docs/missing.md, docs/folder.md", None, "docs/b.md:7 (README.md)"]
    found = named_files([tmp_path], texts)
    assert [f.name for f in found] == ["docs/b.md", "docs/a.md", "README.md"]
    assert found[0].path == str(tmp_path / "docs" / "b.md")


def test_the_repository_is_tried_after_the_registered_folder(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "top.md").write_text("x", encoding="utf-8")
    assert [f.path for f in named_files([tmp_path / "sub", tmp_path], ["top.md"])] == [str(tmp_path / "top.md")]


def test_a_long_text_is_looked_up_and_shown_in_part(tmp_path, monkeypatch):
    for n in range(files.MAX_SHOWN + 5):
        (tmp_path / f"f{n}.md").write_text("x", encoding="utf-8")
    text = " ".join(f"f{n}.md" for n in range(files.MAX_SHOWN + 5))
    assert len(named_files([tmp_path], [text])) == files.MAX_SHOWN
    monkeypatch.setattr(files, "MAX_LOOKED_UP", 3)
    assert len(named_files([tmp_path], [text])) == 3


def test_a_link_out_of_the_project_is_not_followed(tmp_path):
    outside, project = tmp_path / "outside", tmp_path / "project"
    outside.mkdir()
    project.mkdir()
    (outside / "secret.md").write_text("x", encoding="utf-8")
    link = project / "docs"
    if os.name == "nt":  # a junction needs no special rights, unlike a symbolic link
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    assert (link / "secret.md").is_file()  # the link works
    assert named_files([project], ["docs/secret.md"]) == []


def with_file(c, slug: str, **project) -> Path:
    """The project's issue A2 names a file that exists."""
    m = c.app.state.monitors[slug]
    m.project.path.mkdir(exist_ok=True)
    (m.project.path / "plan.md").write_text("x", encoding="utf-8")
    raw = synthetic()
    for issue in raw.issues:
        if issue["id"] == ROLES["A2"]:
            issue["description"] = "Follow plan.md, then \\\\server\\share\\x.md"
    m._adopt(raw)
    m.project = replace(m.project, **project)
    return m.project.path / "plan.md"


def test_an_issue_page_on_this_computer_has_the_button(client):  # noqa: F811
    path = with_file(client, "syn")
    page = client.get(f"/p/syn/issues/{ROLES['A2']}").text
    assert f'data-copy="{path}"' in page and 'aria-label="Copy path of plan.md"' in page
    assert page.count("data-copy=") == 1
    assert f"· {path.parent}</p>" in client.get("/p/syn").text
    with_file(client, "syn", remote="git+https://example.com/r.git")
    assert "data-copy=" not in client.get(f"/p/syn/issues/{ROLES['A2']}").text  # a mirror has no files


def test_no_answer_to_another_device_holds_a_projects_folder(readers_client):  # noqa: F811
    c = readers_client
    file = with_file(c, "alpha")
    folder = str(file.parent)
    m = c.app.state.monitors["alpha"]
    main = str(file.parent.parent / "Main Checkout")  # the registered folder can be a linked worktree
    m.project = replace(m.project, root=main)
    m.status.error = f"bd list failed in {folder}: {json.dumps(folder)}, {main}{os.sep}.beads"
    m.status.warnings = [f"look in {folder.replace(chr(92), '/').upper()}"]
    c.app.state.config = replace(c.app.state.config, problems=(ProjectProblem("Gone", f"{folder}/gone was not found", ()),))
    issue = f"/p/alpha/issues/{ROLES['A2']}"
    pages = ["/", "/feed", "/search?q=a", "/people", "/settings", "/tour", "/healthz", "/api/projects", "/api/status",
             "/p/alpha", "/p/alpha/board", "/p/alpha/insights", issue, f"/p/alpha/explore/{ROLES['A2']}"]
    forms = {form.casefold() for f in (folder, main) for form in (f, f.replace("\\", "/"), json.dumps(f)[1:-1])}
    for url in pages:
        text = c.get(url, headers=ALICE).text.casefold()
        assert not [form for form in forms if form in text], url
    assert "data-copy=" not in c.get(issue, headers=ALICE).text
    assert "Gone" in c.get("/", headers=ALICE).text  # that there is a problem is still said
    # The overview's filter also looks at the folder: it must not say yes or no to a guess.
    assert "/p/alpha" not in c.get("/", params={"q": file.parent.parent.name, "partial": 1}, headers=ALICE).text.split("Recent")[0]
    here = c.get("/settings").text
    assert folder in here and "/gone was not found" in here  # this computer sees it all


def test_the_live_stream_leaves_the_folder_out_too(readers_client):  # noqa: F811
    web_summary = readers_client.app.state.monitors["alpha"].summary()
    assert web_summary["path"]
    shown = Web.for_reader(None, SimpleNamespace(state=SimpleNamespace(remote=True)), web_summary)
    assert "path" not in shown and "root" not in shown and shown["slug"] == "alpha"
    assert Web.for_reader(None, SimpleNamespace(state=SimpleNamespace(remote=False)), web_summary) == web_summary


def test_without_folder():
    assert without_folder(r"no c:\Dev\repo\x, C:/dev/Repo or C:\\Dev\\repo", r"C:\Dev\Repo") == \
        r"no the project's folder\x, the project's folder or the project's folder"
    assert without_folder("text", "") == without_folder("text") == "text"
    assert without_folder("/a/app-wt/x and /a/app/.beads", "/a/app-wt", "/a/app") == \
        "the project's folder/x and the project's folder/.beads"
