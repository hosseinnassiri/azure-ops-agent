from pathlib import Path

from opsagent_tools import estimate_tokens, offload_if_large


def test_small_output_is_untouched(tmp_path: Path) -> None:
    r = offload_if_large("hello", run_id="r", tool_name="t", scratch_dir=tmp_path)
    assert r.content == "hello"
    assert r.offloaded is False
    assert r.path is None


def test_large_output_is_written_and_summarised(tmp_path: Path) -> None:
    text = "\n".join(f"line {i}" for i in range(1000))
    r = offload_if_large(
        text, run_id="run-7", tool_name="whatif", scratch_dir=tmp_path, max_tokens=100, keep_lines=5
    )
    assert r.offloaded is True
    assert r.path is not None
    assert r.path.parent == tmp_path / "run-7"
    assert r.path.read_text() == text
    assert "line 0" in r.content
    assert "line 999" in r.content
    assert "990 lines omitted" in r.content
    assert "line 500" not in r.content


def test_estimate_tokens_rounds_up() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcde") == 2
