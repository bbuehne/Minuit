"""The project root rule shared with CC-Docket, Eponine and Folio (minuit.identity)."""

import subprocess
import sys

import pytest

from minuit.identity import normalize_root, project_root, same_root


@pytest.mark.parametrize("given, root", [
    ("c:/work/app/", "C:\\work\\app"),
    ("C:\\work\\.\\x\\..\\app", "C:\\work\\app"),
    ("c:\\", "C:\\"),
    ("C:\\..\\..", "C:\\"),
    ("\\\\?\\C:\\work", "C:\\work"),
    ("\\\\?\\UNC\\nas\\share\\app\\", "\\\\nas\\share\\app"),
    ("//nas/share/../..", "\\\\nas\\share"),
    ("/home/me/app/", "/home/me/app"),
    ("/home/./me/../you", "/home/you"),
    ("/", "/"),
])
def test_normalize(given, root):
    assert normalize_root(given) == root


def test_letter_case_counts_only_where_the_file_system_says_so(monkeypatch):
    assert same_root("C:\\Work\\App", "C:\\work\\app")
    assert same_root("\\\\NAS\\Share", "\\\\nas\\share")
    monkeypatch.setattr(sys, "platform", "linux")
    assert not same_root("/home/App", "/home/app") and same_root("/home/app", "/home/app")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert same_root("/Users/App", "/Users/app")
    assert not same_root("", "")


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "protocol.file.allow=always", *args], cwd=cwd, check=True, capture_output=True)


def test_a_worktree_is_its_main_repository_and_a_submodule_its_own(tmp_path):
    main, tree, lib = tmp_path / "main", tmp_path / "tree", tmp_path / "lib"
    for repo in (main, lib):
        repo.mkdir()
        git("init", "-q", cwd=repo)
        git("commit", "-q", "--allow-empty", "-m", "x", cwd=repo)
    git("worktree", "add", "-q", str(tree), cwd=main)
    git("submodule", "add", "-q", str(lib), "sub", cwd=main)
    (main / "a" / "b").mkdir(parents=True)
    root = normalize_root(str(main))
    assert project_root(main) == project_root(main / "a" / "b") == project_root(tree) == root
    assert project_root(main / "sub") == normalize_root(str(main / "sub"))


def test_a_folder_outside_git_is_its_own_root(tmp_path):
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / ".git").write_text("not a git file", encoding="utf-8")
    assert project_root(tmp_path / "p") == normalize_root(str(tmp_path / "p"))
