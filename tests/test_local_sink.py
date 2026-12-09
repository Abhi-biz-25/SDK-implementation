"""LocalSink: the only code that writes into the developer's folder."""

import os
import stat

from agent.models import DeliveryContext
from agent.sinks import LocalSink
from config import settings
from conftest import APP, change


def ctx(changes, passed=True):
    return DeliveryContext("issue", changes, "diag", "plan", "DONE", "", passed)


async def test_applies_and_backs_up(repo):
    d = await LocalSink(repo).deliver(ctx([change()]))
    assert d.applied_files == ["app.py"] and not d.error
    assert (repo / "app.py").read_text() == "x = 2\nprint(x)\n"
    (backup,) = repo.glob(".agent_backups/*/app.py")
    assert backup.read_text() == APP
    assert "Backup of the originals" in d.note
    assert not list(repo.glob("*.agent.tmp"))


async def test_backup_can_be_switched_off(repo):
    settings.AGENT_LOCAL_BACKUP = False
    d = await LocalSink(repo).deliver(ctx([change()]))
    assert d.applied_files == ["app.py"]
    assert not (repo / ".agent_backups").exists()


async def test_failed_validation_writes_nothing(repo):
    d = await LocalSink(repo).deliver(ctx([change()], passed=False))
    assert d.applied_files == [] and not d.delivered
    assert "nothing was written" in d.note
    assert (repo / "app.py").read_text() == APP


async def test_apply_unverified_option_marks_the_note(repo):
    settings.AGENT_LOCAL_APPLY_UNVERIFIED = True
    d = await LocalSink(repo).deliver(ctx([change()], passed=False))
    assert d.applied_files == ["app.py"] and "UNVERIFIED" in d.note


async def test_a_file_changed_by_the_user_during_the_run_is_skipped(repo):
    (repo / "app.py").write_text("x = 99\n")  # the developer edited it while the agent was working
    d = await LocalSink(repo).deliver(ctx([change()]))
    assert d.applied_files == []
    assert "changed locally during the run" in d.note
    assert (repo / "app.py").read_text() == "x = 99\n"


async def test_one_conflict_does_not_block_the_other_files(repo):
    (repo / "README.md").write_text("# demo\nuser edit\n")
    changes = [change(), change("README.md", "# demo\n", "# demo!\n")]
    d = await LocalSink(repo).deliver(ctx(changes))
    assert d.applied_files == ["app.py"]
    assert "README.md (changed locally during the run)" in d.note


async def test_crlf_line_endings_survive(repo):
    before, after = "a = 1\r\nb = 2\r\n", "a = 1\r\nb = 3\r\n"
    (repo / "win.py").write_bytes(before.encode())
    await LocalSink(repo).deliver(ctx([change("win.py", before, after)]))
    assert (repo / "win.py").read_bytes() == after.encode()


async def test_paths_outside_the_workspace_or_missing_files_are_skipped(repo, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("keep\n")
    changes = [change("../outside.py", "keep\n", "hacked\n"), change("ghost.py", "a", "b")]
    d = await LocalSink(repo).deliver(ctx(changes))
    assert d.applied_files == []
    assert outside.read_text() == "keep\n"
    assert note_count(d.note) == 2


def note_count(note: str) -> int:
    return note.count("path not valid")


async def test_file_mode_is_kept(repo):
    os.chmod(repo / "app.py", 0o755)
    await LocalSink(repo).deliver(ctx([change()]))
    assert stat.S_IMODE((repo / "app.py").stat().st_mode) == 0o755
