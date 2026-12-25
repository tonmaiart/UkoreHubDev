"""An unfinished merge can never be committed without the teammates' files.

2026-12-25: a cancelled conflict dialog, then Unstage and Submit, dropped 63
incoming files from KafkaProj and pushed a scene full of conflict markers.
"""
import os
import shutil
import subprocess
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from core.exceptions import GitOperationError
from core.vcs.git_service import GitService

CONFLICT = "EXA050.ma"
NEW = "share/new [1] ใหม่.ma"
INCOMING = {NEW: "new\n", "old.ma": "v2\n", "merged.txt": "1 mate\n2\n3\n4\n5\n6\n7 me\n"}
BASE = {"old.ma": "v1\n", "gone.ma": "x\n", "merged.txt": "1\n2\n3\n4\n5\n6\n7\n"}


def git(cwd, *args, ok=True):
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    assert not ok or result.returncode == 0, result.stderr
    return result.stdout


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))


def commit_all(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)


def clone(root, name):
    git(root, "clone", "-c", "core.autocrlf=false", "origin.git", name)
    git(root / name, "config", "user.name", name)
    git(root / name, "config", "user.email", f"{name}@example.com")
    return root / name


def diverge(root, base, theirs, ours):
    """Clone "me", with `theirs` pushed by a teammate and `ours` committed. None deletes a file."""
    git(root, "init", "--bare", "-b", "main", "origin.git")
    mate = clone(root, "mate")
    commits = [(mate, base, "base"), (mate, theirs, "theirs"), (root / "me", ours, "ours")]
    for repo, files, message in commits:
        for path, text in files.items():
            if text is None:
                (repo / path).unlink()
            else:
                write(repo / path, text)
        commit_all(repo, message)
        if repo == mate:
            git(repo, "push", "-u", "origin", "main")
        if message == "base":
            clone(root, "me")
    return root / "me"


@pytest.fixture(scope="module")
def accident(tmp_path_factory):
    """The accident's repos before the pull, built once because that is slow."""
    root = tmp_path_factory.mktemp("accident")
    diverge(
        root,
        BASE,
        {CONFLICT: "theirs\n", NEW: "new\n", "old.ma": "v2\n", "gone.ma": None, "merged.txt": "1 mate\n2\n3\n4\n5\n6\n7\n"},
        {CONFLICT: "ours\n", "merged.txt": "1\n2\n3\n4\n5\n6\n7 me\n"},
    )
    return root


def copy_of(template, root):
    shutil.copytree(template, root, dirs_exist_ok=True)
    git(root / "me", "remote", "set-url", "origin", str(root / "origin.git"))
    return root / "me"


@pytest.fixture
def service():
    return GitService()


@pytest.fixture
def me(tmp_path, accident, service):
    """In the middle of the accident's merge: one add/add conflict, four clean incoming changes."""
    repo = copy_of(accident, tmp_path)
    with pytest.raises(GitOperationError):
        service.pull(repo)
    assert service.get_conflicted_files(repo) == [CONFLICT]
    return repo


def unstage_everything(repo):
    """What Unstage did before the fix, and what a git client still can."""
    git(repo, "reset", "-q", "HEAD", "--", ".")


def head_files(repo, ref="HEAD"):
    paths = [p for p in git(repo, "ls-tree", "-r", "-z", "--name-only", ref).split("\0") if p]
    return {path: git(repo, "show", f"{ref}:{path}") for path in paths}


def is_clean(repo):
    return git(repo, "status", "--porcelain") == ""


# -- GitService ---------------------------------------------------------------


def test_commit_refused_during_merge(me, service):
    git(me, "add", CONFLICT)
    before = git(me, "rev-parse", "HEAD")
    with pytest.raises(GitOperationError, match="isn't finished"):
        service.commit(me, "test")
    assert git(me, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("path", [CONFLICT, NEW, "old.ma", "gone.ma", "merged.txt"])
def test_incoming_files_cannot_be_unstaged_or_reverted(me, service, path):
    before = git(me, "ls-files", "-s")
    with pytest.raises(GitOperationError, match="can't be unstaged"):
        service.unstage_paths(me, [path])
    with pytest.raises(GitOperationError, match="can't be reverted"):
        service.revert_paths(me, modified_paths=[path], untracked_paths=[])
    with pytest.raises(GitOperationError, match="can't be reverted"):
        service.revert_paths(me, modified_paths=[], untracked_paths=[path])
    assert git(me, "ls-files", "-s") == before


def test_own_files_can_be_unstaged_and_reverted_during_merge(me, service):
    write(me / "mine.ma", "mine\n")
    service.stage_paths(me, ["mine.ma"])
    service.unstage_paths(me, ["mine.ma"])
    service.revert_paths(me, modified_paths=[], untracked_paths=["mine.ma"])
    assert not (me / "mine.ma").exists()


def test_unstage_and_revert_work_without_a_merge(tmp_path, service):
    repo = diverge(tmp_path, BASE, {"a.ma": "a\n"}, {"b.ma": "b\n"})
    write(repo / "old.ma", "edit\n")
    service.stage_paths(repo, ["old.ma"])
    service.unstage_paths(repo, ["old.ma"])
    service.revert_paths(repo, modified_paths=["old.ma"], untracked_paths=[])
    assert is_clean(repo)


@pytest.mark.parametrize("keep", ["ours", "theirs"])
@pytest.mark.parametrize("damage", ["none", "unstaged", "unstaged and staged", "unstaged and reverted"])
def test_complete_merge_keeps_every_incoming_file(me, service, damage, keep):
    if damage != "none":
        unstage_everything(me)
    if damage == "unstaged and staged":
        git(me, "add", CONFLICT)
    if damage == "unstaged and reverted":
        git(me, "checkout", "--", ".")
        git(me, "clean", "-fdq")
    assert service.get_conflicted_files(me) == [CONFLICT]
    service.resolve_conflict_file(me, CONFLICT, keep)
    assert service.complete_merge(me) == []
    assert head_files(me) == {**INCOMING, CONFLICT: f"{keep}\n"}
    assert is_clean(me)
    assert len(git(me, "rev-parse", "HEAD^@").split()) == 2


def test_complete_merge_keeps_edit_made_after_unstaging(me, service):
    unstage_everything(me)
    write(me / "old.ma", "v2 and my edit\n")
    service.resolve_conflict_file(me, CONFLICT, "ours")
    assert service.complete_merge(me) == ["old.ma"]
    assert head_files(me)["old.ma"] == "v2\n"
    assert (me / "old.ma").read_text() == "v2 and my edit\n"


def test_complete_merge_refuses_open_conflict(me, service):
    with pytest.raises(GitOperationError, match="still have conflicts"):
        service.complete_merge(me)
    git(me, "add", CONFLICT)
    with pytest.raises(GitOperationError, match="conflict markers"):
        service.complete_merge(me)
    assert service.has_unresolved_merge(me)


def test_conflict_merged_by_hand_is_kept(me, service):
    write(me / CONFLICT, "both\n")
    git(me, "add", CONFLICT)
    assert service.get_conflicted_files(me) == []
    service.complete_merge(me)
    assert head_files(me)[CONFLICT] == "both\n"


def test_binary_conflict_staged_without_choosing_is_still_asked(tmp_path, service):
    repo = diverge(tmp_path, BASE, {"rig.mb": b"\0theirs"}, {"rig.mb": b"\0ours"})
    with pytest.raises(GitOperationError):
        service.pull(repo)
    git(repo, "add", "rig.mb")
    assert service.get_conflicted_files(repo) == ["rig.mb"]
    service.resolve_conflict_file(repo, "rig.mb", "theirs")
    service.complete_merge(repo)
    assert (repo / "rig.mb").read_bytes() == b"\0theirs"


@pytest.mark.parametrize("keep, content", [("ours", None), ("theirs", "v2\n")])
def test_conflict_with_a_deleted_file(tmp_path, service, keep, content):
    repo = diverge(tmp_path, BASE, {"old.ma": "v2\n"}, {"old.ma": None})
    with pytest.raises(GitOperationError):
        service.pull(repo)
    assert service.get_conflicted_files(repo) == ["old.ma"]
    service.resolve_conflict_file(repo, "old.ma", keep)
    service.complete_merge(repo)
    assert head_files(repo).get("old.ma") == content
    assert is_clean(repo)


def test_conflict_in_a_file_we_renamed(tmp_path, service):
    long = "".join(f"line {i}\n" for i in range(20))
    repo = diverge(tmp_path, {"a.ma": long}, {"a.ma": long + "theirs\n"}, {"a.ma": None, "b.ma": long + "ours\n"})
    with pytest.raises(GitOperationError):
        service.pull(repo)
    assert service.get_conflicted_files(repo) == ["b.ma"]
    service.resolve_conflict_file(repo, "b.ma", "theirs")
    service.complete_merge(repo)
    assert head_files(repo) == {"b.ma": long + "theirs\n"}


def test_teammates_pushed_markers_do_not_block_the_merge(tmp_path, service):
    broken = "<<<<<<< HEAD\na\n=======\nb\n>>>>>>> x\n"
    repo = diverge(tmp_path, BASE, {CONFLICT: "theirs\n", "broken.ma": broken}, {CONFLICT: "ours\n"})
    with pytest.raises(GitOperationError):
        service.pull(repo)
    service.resolve_conflict_file(repo, CONFLICT, "ours")
    service.complete_merge(repo)
    assert head_files(repo)["broken.ma"] == broken


def test_commit_refuses_conflict_markers(tmp_path, service):
    repo = diverge(tmp_path, BASE, {"a.ma": "a\n"}, {"b.ma": "b\n"})
    write(repo / "ok.ma", "text <<<<<<< x\n>>>>>>> only one\n")
    service.stage_paths(repo, ["ok.ma"])
    service.commit(repo, "fine")
    write(repo / "bad [1].mb", b"\0\n<<<<<<< HEAD\r\na\r\n=======\r\nb\r\n>>>>>>> x\r\n")
    service.stage_paths(repo, ["bad [1].mb"])
    with pytest.raises(GitOperationError, match="conflict markers"):
        service.commit(repo, "broken")
    (repo / "bad [1].mb").unlink()  # still broken in the index
    with pytest.raises(GitOperationError, match="conflict markers"):
        service.commit(repo, "broken")


def test_first_commit_and_staged_delete(tmp_path, service):
    repo = tmp_path / "empty"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    service.set_user_identity(repo, "me", "me@example.com")
    write(repo / "a.ma", "a\n")
    service.stage_paths(repo, ["a.ma"])
    service.commit(repo, "first")
    (repo / "a.ma").unlink()
    service.stage_paths(repo, ["a.ma"])
    service.commit(repo, "delete")
    assert head_files(repo) == {}


@pytest.mark.parametrize("damage", ["none", "unstaged", "unstaged and staged", "unstaged and reverted"])
def test_abort_goes_back_and_the_next_pull_works(me, service, damage):
    before = head_files(me)
    if damage != "none":
        unstage_everything(me)
    if damage == "unstaged and staged":
        git(me, "add", CONFLICT)
    if damage == "unstaged and reverted":
        git(me, "checkout", "--", ".")
        git(me, "clean", "-fdq")
    write(me / "mine.ma", "mine\n")
    git(me, "add", "mine.ma")
    service.abort_merge(me)
    assert not service.has_unresolved_merge(me)
    assert (me / "mine.ma").read_text() == "mine\n"
    (me / "mine.ma").unlink()
    assert is_clean(me)
    assert head_files(me) == before
    with pytest.raises(GitOperationError):
        service.pull(me)
    assert service.get_conflicted_files(me) == [CONFLICT]


@pytest.mark.parametrize("path", ["old.ma", NEW, CONFLICT])
@pytest.mark.parametrize("stage", [False, True])
def test_abort_refuses_to_lose_edits(me, service, path, stage):
    unstage_everything(me)
    write(me / path, "my edit\n")
    if stage:
        git(me, "add", path)
    with pytest.raises(GitOperationError, match="would lose those edits"):
        service.abort_merge(me)
    assert (me / path).read_text() == "my edit\n"
    assert service.has_unresolved_merge(me)


def test_auto_untrack_leaves_a_merge_alone(me, service):
    before = git(me, "ls-files", "-s")
    service.safe_untrack_and_clean_ignored(me)
    assert git(me, "ls-files", "-s") == before


def test_too_old_git_refuses_instead_of_guessing(me, service):
    real = service._run_capture

    def old_git(args, *rest, **kwargs):
        if args[0] == "merge-tree":
            raise GitOperationError("usage: git merge-tree")
        return real(args, *rest, **kwargs)

    with mock.patch.object(service, "_run_capture", old_git):
        for action in (
            lambda: service.commit(me, "x"),
            lambda: service.unstage_paths(me, ["old.ma"]),
            lambda: service.complete_merge(me),
            lambda: service.abort_merge(me),
        ):
            with pytest.raises(GitOperationError):
                action()
    assert service.has_unresolved_merge(me)


# -- Submit page --------------------------------------------------------------

_WORKERS = ("_git_worker", "_stream_worker", "_stage_worker", "_unstage_worker", "_revert_worker")


@pytest.fixture
def page(tmp_path, accident, service):
    """The real Submit page on clone "me", with its dialogs answered by the test."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    import plugins.core.submit.repo_git_status_page as module

    copy_of(accident, tmp_path)
    answers = SimpleNamespace(resolve=None, confirm=False, asked=[])

    def conflict_dialog(_parent, *, conflicted_files, **_kwargs):
        answers.asked.append(conflicted_files)
        return SimpleNamespace(
            exec=lambda: answers.resolve is not None,
            resolutions=lambda: {path: answers.resolve for path in conflicted_files},
        )

    commit_dialog = SimpleNamespace(exec=lambda: True, message=lambda: "test", amend=lambda: False)
    with (
        mock.patch.object(module.RepoGitStatusPage, "refresh_status"),
        mock.patch.object(module, "ConflictResolutionDialog", conflict_dialog),
        mock.patch.object(module, "CommitDialog", lambda _parent: commit_dialog),
        mock.patch.object(module, "confirm_action", lambda *_: answers.confirm),
        mock.patch.object(module, "QMessageBox") as box,
    ):
        page = module.RepoGitStatusPage(
            store=mock.Mock(), local_config_store=SimpleNamespace(github_username="me"), git_service=service
        )
        page._project = SimpleNamespace(id="p")
        page._repo = SimpleNamespace(id="r", name="me", local_path="me", git_url=str(tmp_path / "origin.git"))
        page._workspace_root = str(tmp_path)

        def do(action, *args):
            action(*args)
            deadline = time.monotonic() + 30
            quiet = 0
            while quiet < 3:  # a finished worker's slot may start the next one
                assert time.monotonic() < deadline, "worker still running"
                app.processEvents()
                running = any(w is not None and w.isRunning() for w in (getattr(page, name) for name in _WORKERS))
                quiet = 0 if running else quiet + 1
                time.sleep(0.005)
            page._last_status = service.get_status(tmp_path / "me")

        yield SimpleNamespace(page=page, do=do, answers=answers, box=box, me=tmp_path / "me", origin=tmp_path / "origin.git")


def the_accident(ui):
    """Sync, cancel the conflict dialog, unstage what came in, stage the conflicted file, submit."""
    ui.do(ui.page.start_sync)
    ui.do(ui.page._start_unstage, [change.path for change in ui.page._last_status.staged_changes])
    ui.do(ui.page._start_stage, [CONFLICT])
    ui.do(ui.page._on_submit_all_staged_clicked)


def test_the_accident_pushes_nothing(page):
    before = git(page.origin, "rev-parse", "main")
    the_accident(page)
    assert git(page.origin, "rev-parse", "main") == before
    assert page.answers.asked == [[CONFLICT], [CONFLICT]]
    assert page.box.warning.call_args.args[1] == "Restore Failed"


def test_submit_finishes_a_merge_damaged_before_the_fix(page):
    page.do(page.page.start_sync)
    unstage_everything(page.me)
    git(page.me, "add", CONFLICT)
    page.answers.resolve = "ours"
    page.do(page.page._on_submit_all_staged_clicked)
    assert head_files(page.origin, "main") == {**INCOMING, CONFLICT: "ours\n"}
    assert is_clean(page.me)


def test_submit_asks_before_finishing_a_merge_without_conflicts(page):
    page.do(page.page.start_sync)
    write(page.me / CONFLICT, "both\n")
    git(page.me, "add", CONFLICT)
    before = git(page.origin, "rev-parse", "main")
    page.do(page.page._on_submit_all_staged_clicked)
    assert git(page.origin, "rev-parse", "main") == before
    page.answers.confirm = True
    page.do(page.page._on_submit_all_staged_clicked)
    assert head_files(page.origin, "main") == {**INCOMING, CONFLICT: "both\n"}


def test_submit_can_cancel_the_merge(page):
    failed = []
    page.page.sync_failed.connect(failed.append)
    page.do(page.page.start_sync)
    assert failed == ["Merge not finished"]
    before = git(page.origin, "rev-parse", "main")
    page.answers.confirm = True
    page.do(page.page._on_submit_all_staged_clicked)
    assert not page.page.git_service.has_unresolved_merge(page.me)
    assert is_clean(page.me)
    assert git(page.origin, "rev-parse", "main") == before


def test_ordinary_submit_still_pushes(page):
    page.do(page.page.start_sync)
    page.answers.resolve = "ours"
    page.do(page.page._on_submit_all_staged_clicked)
    write(page.me / "mine.ma", "mine\n")
    page.do(page.page._start_stage, ["mine.ma"])
    page.do(page.page._on_submit_all_staged_clicked)
    assert head_files(page.origin, "main") == {**INCOMING, CONFLICT: "ours\n", "mine.ma": "mine\n"}
