"""Unit tests for OpencodeRunner under the unified article-compact-v2 contract."""
from __future__ import annotations

import json
from pathlib import Path

from src.agent import opencode_runner as ocr

PARAS = ["VN-Index tăng hơn 15 điểm trong phiên.", "Dòng tiền lan tỏa sang nhóm bluechip."]
GOOD = {
    "i": 0,
    "e": [["VN-Index", "IDX"]],
    "s": "Chỉ số VN-Index tăng điểm mạnh mẽ trong phiên giao dịch.",
    "k": ["Chỉ số tăng hơn 15 điểm", "Dòng tiền lan tỏa sang bluechip"],
    "im": "Dòng tiền lan tỏa sang nhóm vốn hóa lớn củng cố xu hướng tăng điểm của thị trường.",
    "sn": "pos",
    "ts": "today",
    "c": [0, 1],
}


class _MockCompletedProcess:
    def __init__(self, stdout: str, stderr: str = "", returncode: int = 0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _make_ndjson(text_payload: str) -> str:
    lines = [
        json.dumps({"type": "step_start", "timestamp": 123}),
        json.dumps({"type": "text", "part": {"text": text_payload}}),
        json.dumps({"type": "step_finish", "part": {"tokens": {"input": 100, "output": 50, "total": 150}}}),
    ]
    return "\n".join(lines)


def _run(tmp_path: Path, monkeypatch, reply_text: str):
    task = tmp_path / "article_W_01.task.json"
    packet_text = json.dumps(
        {"d": "2026-10-21", "n": 1, "a": [{"i": 0, "t": "Thị trường tăng", "p": PARAS}]},
        ensure_ascii=False,
    )
    task.write_text(packet_text, encoding="utf-8")
    called_cmd: list[str] = []
    seen_kwargs: list[dict] = []

    def fake_subprocess_run(cmd, **kwargs):
        called_cmd.extend(cmd)
        seen_kwargs.append(kwargs)
        return _MockCompletedProcess(stdout=_make_ndjson(reply_text))

    monkeypatch.setattr(ocr.subprocess, "run", fake_subprocess_run)
    runner = ocr.OpencodeRunner(stagger_seconds=0)
    res = runner.run_batch("article_W_01", task, tmp_path / "out", force=True)
    return res, called_cmd, seen_kwargs


def test_opencode_runner_thanh_cong_ghi_output_va_meta(tmp_path: Path, monkeypatch):
    """Verify OpencodeRunner succeeds with --standalone in an isolated empty cwd and writes output/meta."""
    reply_json = json.dumps([GOOD], ensure_ascii=False)
    res, called_cmd, seen_kwargs = _run(tmp_path, monkeypatch, reply_json)

    assert res.ok is True
    assert res.status == "OK"
    assert len(res.records) == 1
    assert "run" in called_cmd
    assert "--standalone" in called_cmd
    assert "--format" in called_cmd
    assert "json" in called_cmd
    assert ocr.DEFAULT_MODEL in called_cmd
    assert seen_kwargs and Path(seen_kwargs[0]["cwd"]).name.startswith("oc_article_W_01_")

    out_file = tmp_path / "out" / "article_W_01.output.json"
    meta_file = tmp_path / "out" / "article_W_01.meta.json"
    assert out_file.exists()
    assert meta_file.exists()

    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    assert meta["agent_provider"] == "opencode-native"
    assert meta["contract_version"] == "article-compact-v2"
    assert meta["items_valid"] == 1
    assert meta["usage"]["total_tokens"] == 150


def test_opencode_runner_tu_choi_ban_ghi_loi_hop_dong(tmp_path: Path, monkeypatch):
    """Verify OpencodeRunner rejects records violating implication minimum length."""
    bad_record = {**GOOD, "im": "Ngắn", "sn": "pos"}
    reply_json = json.dumps([bad_record], ensure_ascii=False)
    res, _, _ = _run(tmp_path, monkeypatch, reply_json)

    assert res.ok is False
    assert res.status == "FATAL"
    assert "short:im" in res.error_message


def test_opencode_runner_tai_su_dung_cache(tmp_path: Path, monkeypatch):
    """Verify cached batch output is reused without spawning opencode when force=False."""
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "article_W_01.output.json"
    out_file.write_text(json.dumps([GOOD]), encoding="utf-8")

    task = tmp_path / "article_W_01.task.json"
    task.write_text(json.dumps({"a": [{"i": 0}]}), encoding="utf-8")

    called = []

    def fake_subprocess_run(cmd, **kwargs):
        called.append(cmd)
        return _MockCompletedProcess(stdout="")

    monkeypatch.setattr(ocr.subprocess, "run", fake_subprocess_run)
    runner = ocr.OpencodeRunner(stagger_seconds=0)
    res = runner.run_batch("article_W_01", task, out_dir, force=False)

    assert res.ok is True
    assert len(called) == 0


def test_opencode_runner_falls_back_on_quota_and_retries_boot_race(tmp_path: Path, monkeypatch):
    """Verify standalone boot race retries the same model and HTTP 429 advances to the backup model."""
    task = tmp_path / "article_W_02.task.json"
    task.write_text(
        json.dumps({"d": "2026-12-21", "n": 1, "a": [{"i": 0, "t": "Thị trường tăng", "p": PARAS}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    calls: list[str] = []

    def fake_subprocess_run(cmd, **kwargs):
        model = cmd[cmd.index("-m") + 1]
        calls.append(model)
        if len(calls) == 1:
            return _MockCompletedProcess(
                stdout="",
                stderr="Error: Standalone server exited before reporting ready",
                returncode=1,
            )
        if len(calls) == 2:
            err_ev = json.dumps({"type": "error", "error": {"message": "429 rate limit exceeded"}})
            return _MockCompletedProcess(stdout=err_ev, stderr="", returncode=1)
        return _MockCompletedProcess(stdout=_make_ndjson(json.dumps([GOOD], ensure_ascii=False)))

    monkeypatch.setattr(ocr.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(ocr.time, "sleep", lambda _: None)
    runner = ocr.OpencodeRunner(
        model="opencode/hy4-flash-free#none",
        fallback_models=["opencode/muse-ember-1.1-free"],
        stagger_seconds=0,
    )
    res = runner.run_batch("article_W_02", task, tmp_path / "out", force=True)

    assert res.ok is True
    assert calls == [
        "opencode/hy4-flash-free#none",
        "opencode/hy4-flash-free#none",
        "opencode/muse-ember-1.1-free",
    ]


def test_opencode_runner_batch_caps_and_quota_status(tmp_path: Path, monkeypatch):
    """Verify batch caps filter oversized models and exhausted cascade reports QUOTA for circuit breakers."""
    runner = ocr.OpencodeRunner(
        model="opencode/hy4-flash-free#none",
        fallback_models=[
            "opencode/muse-ember-1.1-free",
            "opencode/nemotron-3.5-super-vl-free#none",
            "opencode/iceman-free",
        ],
        stagger_seconds=0,
    )
    assert "opencode/iceman-free" in runner._eligible_models(10)
    assert "opencode/iceman-free" not in runner._eligible_models(25)
    assert "opencode/nemotron-3.5-super-vl-free#none" in runner._eligible_models(25)
    assert "opencode/nemotron-3.5-super-vl-free#none" not in runner._eligible_models(50)

    task = tmp_path / "article_W_03.task.json"
    task.write_text(
        json.dumps({"d": "2026-12-21", "n": 1, "a": [{"i": 0, "t": "Thị trường tăng", "p": PARAS}]}, ensure_ascii=False),
        encoding="utf-8",
    )

    def fake_429(cmd, **kwargs):
        return _MockCompletedProcess(
            stdout=json.dumps({"type": "error", "error": {"message": "429 quota exceeded"}}),
            returncode=1,
        )

    monkeypatch.setattr(ocr.subprocess, "run", fake_429)
    monkeypatch.setattr(ocr.time, "sleep", lambda _: None)
    res = runner.run_batch("article_W_03", task, tmp_path / "out", force=True)
    assert res.ok is False
    assert res.status == "QUOTA"


def test_opencode_free_usage_limit_classified_as_quota(tmp_path: Path, monkeypatch):
    """Verify OpenCode 'Free usage limit reached' maps to QUOTA instead of FATAL."""
    task = tmp_path / "article_W_04.task.json"
    task.write_text(
        json.dumps({"d": "2026-12-22", "n": 1, "a": [{"i": 0, "t": "Thị trường tăng", "p": PARAS}]}, ensure_ascii=False),
        encoding="utf-8",
    )

    def fake_limit(cmd, **kwargs):
        return _MockCompletedProcess(
            stdout=json.dumps({
                "type": "error",
                "error": {
                    "message": "Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going, or switch models."
                },
            }),
            returncode=1,
        )

    monkeypatch.setattr(ocr.subprocess, "run", fake_limit)
    monkeypatch.setattr(ocr.time, "sleep", lambda _: None)
    runner = ocr.OpencodeRunner(
        model="opencode/hy4-flash-free#none",
        fallback_models=["opencode/nemotron-3.5-super-vl-free#none"],
        stagger_seconds=0,
    )
    res = runner.run_batch("article_W_04", task, tmp_path / "out", force=True)
    assert res.ok is False
    assert res.status == "QUOTA"
