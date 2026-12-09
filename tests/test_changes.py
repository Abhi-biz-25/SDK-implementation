from agent.changes import collect_changes, signature, unified_diff
from conftest import APP, change


def test_only_files_that_really_differ_are_reported(repo, tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "app.py").write_text("x = 2\nprint(x)\n")
    (run / "README.md").write_text("# demo\n")  # touched but unchanged
    found = collect_changes(repo, run, {"app.py", "README.md", "ghost.py"})
    assert [c.path for c in found] == ["app.py"]
    assert found[0].before == APP and found[0].after == "x = 2\nprint(x)\n"


def test_crlf_is_preserved(tmp_path):
    base, run = tmp_path / "b", tmp_path / "r"
    base.mkdir(), run.mkdir()
    (base / "w.txt").write_bytes(b"a\r\nb\r\n")
    (run / "w.txt").write_bytes(b"a\r\nc\r\n")
    assert collect_changes(base, run, {"w.txt"})[0].after == "a\r\nc\r\n"


def test_binary_files_are_skipped(tmp_path):
    base, run = tmp_path / "b", tmp_path / "r"
    base.mkdir(), run.mkdir()
    (base / "i.bin").write_bytes(b"\xff\xfe\x00")
    (run / "i.bin").write_bytes(b"\xff\xfe\x01")
    assert collect_changes(base, run, {"i.bin"}) == []


def test_unified_diff_and_truncation():
    d = unified_diff([change()])
    assert "--- a/app.py" in d and "-x = 1" in d and "+x = 2" in d
    assert unified_diff([change(after=APP + "y\n" * 5000)], max_chars=200).endswith("...[diff truncated]")


def test_signature_changes_with_the_content():
    assert signature([change()]) == signature([change()])
    assert signature([change()]) != signature([change(after="x = 3\n")])
