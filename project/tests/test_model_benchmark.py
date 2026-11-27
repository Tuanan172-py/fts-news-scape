"""Unit and subprocess tests for the isolated next-gen model benchmark workflow."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import model_benchmark as mb
from src.agent.agy_runner import AgyExecutionResult
from src.agent.model_policy import ENV_MODEL_PROFILE


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_parse_arm_spec_validation():
    """Verify valid and malformed arm spec parsing."""
    assert mb.parse_arm_spec("gemini-4-hydrogen-low:25") == ("gemini-4-hydrogen-low", 25)
    with pytest.raises(ValueError):
        mb.parse_arm_spec("gemini-4-hydrogen-low")
    with pytest.raises(ValueError):
        mb.parse_arm_spec("gemini-4-hydrogen-low:0")


def test_assert_safe_output_dir_blocks_live_data_root(tmp_path):
    """Verify benchmark refuses to write inside live operational data directories."""
    fake_live = tmp_path / "live_data"
    fake_live.mkdir()
    with pytest.raises(ValueError, match="live data root"):
        mb.assert_safe_output_dir(fake_live / "bench_out", live_roots=(fake_live,))

    safe_out = tmp_path / "isolated_bench"
    assert mb.assert_safe_output_dir(safe_out, live_roots=(fake_live,)) == safe_out.resolve()


def test_check_live_breaker_detects_open_state(tmp_path):
    """Verify read-only breaker check halts benchmark when live breaker is OPEN."""
    ops_db = tmp_path / "ops.db"
    conn = sqlite3.connect(ops_db)
    conn.execute(
        "CREATE TABLE provider_breakers "
        "(provider TEXT, state TEXT, consecutive_failures INT, last_class TEXT)"
    )
    conn.execute(
        "CREATE TABLE ops_waves (wave_id TEXT, status TEXT, step TEXT, opened_at TEXT)"
    )
    conn.execute("INSERT INTO provider_breakers VALUES ('agy', 'OPEN', 2, 'QUOTA')")
    conn.commit()
    conn.close()

    ok, detail = mb.check_live_breaker(ops_db)
    assert ok is False
    assert "OPEN" in detail


def test_run_arm_and_inter_arm_agreement(tmp_path):
    """Verify run_arm aggregates tokens, errors and inter-arm agreement without live calls."""
    sample = [
        {
            "article_id": f"art-{idx}",
            "domain": "cafef.vn" if idx % 2 == 0 else "vietstock.vn",
            "published_at": "2026-11-27T08:00:00",
            "title": f"HPG công bố kết quả kinh doanh quý {idx + 1}",
            "paragraphs": [
                "Tập đoàn Hòa Phát ghi nhận tăng trưởng doanh thu mạnh trong quý báo cáo.",
                "Biên lợi nhuận cải thiện nhờ giá nguyên liệu đầu vào hạ nhiệt rõ rệt.",
            ],
        }
        for idx in range(4)
    ]

    class FakeRunner:
        def __init__(self, *, model, profile_root, work_root):
            self.model = model

        def run_batch(self, batch_id, task_path, out_dir):
            data = json.loads(task_path.read_text(encoding="utf-8"))
            recs = [
                {
                    "i": item["i"],
                    "e": [["HPG", "TIC"]],
                    "s": "Doanh thu HPG tăng trưởng tích cực.",
                    "k": ["Doanh thu tăng", "Biên lợi nhuận cải thiện"],
                    "im": "Triển vọng lợi nhuận quý tới tích cực cho cổ phiếu HPG trên sàn HOSE.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0, 1],
                    "ek": "EARNINGS_FINANCE",
                }
                for item in data["a"]
            ]
            (out_dir / f"{batch_id}.meta.json").write_text(
                json.dumps({"domain_errors": []}),
                encoding="utf-8",
            )
            return AgyExecutionResult(
                ok=True,
                batch_id=batch_id,
                status="OK",
                records=recs,
                usage={
                    "input_tokens": 2000,
                    "cache_read_tokens": 400,
                    "output_tokens": 500,
                    "thinking_tokens": 200 if "hydrogen" in self.model else 0,
                    "total_tokens": 2500,
                },
                latency_seconds=4.0,
            )

    base_sum, base_recs = mb.run_arm(
        "gemini-3.8-flash-low", 2, sample, tmp_path / "bench", runner_factory=FakeRunner
    )
    cand_sum, cand_recs = mb.run_arm(
        "gemini-4-hydrogen-low", 2, sample, tmp_path / "bench", runner_factory=FakeRunner
    )
    assert base_sum["valid_rate"] == 1.0
    assert cand_sum["thinking_share_of_output"] == pytest.approx(0.4)
    ag = mb.compute_inter_arm_agreement(cand_recs, base_recs)
    assert ag["shared"] == 4
    assert ag["agree_sn"] == 1.0
    assert ag["agree_ek"] == 1.0
    assert ag["tic_f1"] == 1.0


def test_sentinel_resolves_model_from_policy(monkeypatch, tmp_path):
    """Verify ops-sentinel resolves model from models.yaml instead of hardcoded 3.8 Flash."""
    from src.ops import sentinel

    captured_cmd: list[str] = []

    def fake_run(cmd, **kwargs):
        captured_cmd.extend(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({"type": "result", "data": {"response": '{"chan_doan":"ok","nguyen_nhan":[],"lenh_de_xuat":"none","ly_do":"ok"}'}}),
            stderr="",
        )

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv(ENV_MODEL_PROFILE, "nextgen")
    monkeypatch.setattr(sentinel.subprocess, "run", fake_run)

    out = sentinel.call_agy("test context")
    assert "chan_doan" in out
    m_idx = captured_cmd.index("--model")
    assert captured_cmd[m_idx + 1] == "gemini-4-hydrogen-medium"


def test_cli_inspect_and_help_via_subprocess():
    """Verify model_benchmark.py CLI runs cleanly over piped stdout in a real subprocess."""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    r_help = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "model_benchmark.py"), "--help"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
    )
    assert r_help.returncode == 0
    assert "Benchmark next-generation Gemini models" in r_help.stdout

    r_ins = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "model_benchmark.py"), "inspect", "--profile", "nextgen"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
    )
    assert r_ins.returncode == 0
    assert "gemini-4-hydrogen-low" in r_ins.stdout
    assert "repair2=gemini-4-hydrogen-medium" in r_ins.stdout


def test_run_arm_separates_unreturned_ids_from_domain_errors(tmp_path):
    """Verify domain validation rejections are not double-counted as truncated missing_ids."""
    sample = [
        {
            "article_id": f"art-{idx}",
            "domain": "cafef.vn",
            "published_at": "2026-11-27T08:00:00",
            "title": f"Tin tức thị trường số {idx + 1}",
            "paragraphs": [
                "Nội dung đoạn thứ nhất đủ dài để trích dẫn hợp lệ.",
                "Nội dung đoạn thứ hai đủ dài để trích dẫn hợp lệ.",
            ],
        }
        for idx in range(4)
    ]

    class OneDomainErrRunner:
        def __init__(self, *, model, profile_root, work_root):
            self.model = model

        def run_batch(self, batch_id, task_path, out_dir):
            data = json.loads(task_path.read_text(encoding="utf-8"))
            recs = [
                {
                    "i": item["i"],
                    "e": [],
                    "s": "Tóm tắt.",
                    "k": ["Ý 1", "Ý 2"],
                    "im": "Hàm ý đủ bốn mươi ký tự hợp lệ cho kiểm thử đơn vị.",
                    "sn": "neu",
                    "ts": "week",
                    "c": [0, 1],
                }
                for item in data["a"][1:]
            ]
            (out_dir / f"{batch_id}.meta.json").write_text(
                json.dumps({"domain_errors": ["i=0: missing:c"]}),
                encoding="utf-8",
            )
            return AgyExecutionResult(
                ok=False,
                batch_id=batch_id,
                status="PARTIAL",
                records=recs,
                usage={"input_tokens": 1000, "output_tokens": 400, "total_tokens": 1400},
                latency_seconds=3.0,
            )

    summary, _recs = mb.run_arm(
        "gemini-4-hydrogen-low", 4, sample, tmp_path / "bench", runner_factory=OneDomainErrRunner
    )
    assert summary["items_valid"] == 3
    assert summary["domain_errors"] == 1
    assert summary["missing_ids"] == 0
    assert summary["missing_rate"] == 0.0

