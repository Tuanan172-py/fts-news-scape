"""Kiểm thử hồi quy M1b cho agy_runner, breakers, prefix ADR-0024 và OpenRouter failover."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))
if str(PROJECT / "scripts") not in sys.path:
    sys.path.insert(0, str(PROJECT / "scripts"))

import article_run  # noqa: E402
import build_article_prefix  # noqa: E402
from src.agent import agy_runner as agy  # noqa: E402
from src.agent import article_contract as ac  # noqa: E402
from src.agent import openrouter_runner as orr  # noqa: E402
from src.agent.prefix import PRESET_PATH, compare_persona  # noqa: E402
from src.ops import breakers as br  # noqa: E402
from src.ops.store import OpsStore  # noqa: E402

SAMPLE_AGY_MODELS_OUT = (
    "Fetching available models...\n"
    "gemini-4-neon-low\tGemini 4 Neon (Low)\n"
    "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n"
    "gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n"
    "gemini-pro-orchestrator-neon\tOrchestrator (Neon)\n"
    "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
)

PARAS = [
    "VN-Index tăng hơn 15 điểm trong phiên giao dịch hôm nay nhờ nhóm ngân hàng.",
    "Dòng tiền lan tỏa sang nhóm cổ phiếu vốn hóa lớn với thanh khoản cải thiện.",
]
GOOD_REC = {
    "i": 0,
    "e": [["VN-Index", "IDX", "P", "+"]],
    "s": "Chỉ số VN-Index tăng mạnh hơn 15 điểm.",
    "k": ["Chỉ số tăng điểm rõ rệt", "Dòng tiền lan rộng"],
    "im": "Dòng tiền lan tỏa báo hiệu xu hướng tích cực cho thị trường chứng khoán.",
    "sn": "pos",
    "ts": "today",
    "c": [0, 1],
    "ek": "MKT_FLOW",
    "hz": "act",
}


@dataclass
class _MockProc:
    stdout: str
    stderr: str
    returncode: int


def test_agy_model_precedence_and_defaults(monkeypatch):
    """Kiểm tra DEFAULT_MODEL mới và thứ tự ưu tiên cấu hình mô hình agy."""
    assert agy.DEFAULT_MODEL == "gemini-4-hydrogen-low"
    assert agy.AGY_FALLBACK_MODELS == ("gemini-4-hydrogen-low", "gemini-4-neon-low")

    monkeypatch.setenv("MONOCLE_AGY_MODEL", "gemini-4-neon-low")
    assert agy.configured_agy_model("gemini-4-hydrogen-high") == "gemini-4-hydrogen-high"
    assert agy.configured_agy_model(None) == "gemini-4-neon-low"

    monkeypatch.delenv("MONOCLE_AGY_MODEL", raising=False)
    monkeypatch.setattr(agy, "_ops_agy_model", lambda: "gemini-4-carbon-low")
    assert agy.configured_agy_model(None) == "gemini-4-carbon-low"

    monkeypatch.setattr(agy, "_ops_agy_model", lambda: "")
    assert agy.configured_agy_model(None) == "gemini-4-hydrogen-low"


def test_parse_agy_models_and_models_match():
    """Kiểm tra phân tích bảng `agy models` và đối chiếu ID máy với tên hiển thị."""
    catalog = agy.parse_agy_models(SAMPLE_AGY_MODELS_OUT)
    assert catalog["gemini-4-hydrogen-low"] == "Gemini 4 Hydrogen (Low)"
    assert catalog["gemini-pro-orchestrator-neon"] == "Orchestrator (Neon)"

    assert agy.models_match("gemini-4-hydrogen-low", "Gemini 4 Hydrogen (Low)", catalog)
    assert agy.models_match("gemini-pro-orchestrator-neon", "Orchestrator (Neon)", catalog)
    assert not agy.models_match("gemini-4-hydrogen-low", "Gemini 4 Hydrogen (High)", catalog)
    assert not agy.models_match("gemini-4-hydrogen-low", "gemini-4-neon-low", catalog)


def test_resolve_agy_model_allowlist_only():
    """Fallback chỉ chọn ứng viên trong allowlist, không tự nhảy sang Claude đắt đỏ."""
    only_neon_and_claude = {
        "gemini-4-neon-low": "Gemini 4 Neon (Low)",
        "claude-opus-5-5-high": "Claude Opus 5.5 (High)",
    }
    with pytest.warns(RuntimeWarning):
        resolved, info = agy.resolve_agy_model(
            "gemini-3.8-flash-low", available=only_neon_and_claude
        )
    assert resolved == "gemini-4-neon-low"
    assert info["fallback_used"] is True
    assert info["requested_model"] == "gemini-3.8-flash-low"

    # Nếu không có ứng viên nào trong allowlist, giữ nguyên yêu cầu để fail loudly
    only_claude = {"claude-opus-5-5-high": "Claude Opus 5.5 (High)"}
    resolved2, info2 = agy.resolve_agy_model("gemini-3.8-flash-low", available=only_claude)
    assert resolved2 == "gemini-3.8-flash-low"
    assert info2["fallback_used"] is False
    assert info2["reason"] == "no_allowlist_candidate_available"


def test_agy_runner_caches_discovery_and_normalizes_init(tmp_path):
    """Discovery chỉ chạy 1 lần trong run_wave, chấp nhận display name ở init và ghi fallback meta."""
    task_dir, out_dir = tmp_path / "tasks", tmp_path / "out"
    task_dir.mkdir()
    out_dir.mkdir()

    batches = []
    for idx in (1, 2):
        bid = f"article_W1_{idx:02d}"
        tp = task_dir / f"{bid}.task.json"
        tp.write_text(
            json.dumps({"d": "2026-12-01", "n": 1, "a": [{"i": 0, "t": "T", "p": PARAS}]}),
            encoding="utf-8",
        )
        batches.append({"batch_id": bid, "path": str(tp)})

    calls = {"discovery": 0, "cmds": []}

    def fake_discovery():
        calls["discovery"] += 1
        return {"gemini-4-neon-low": "Gemini 4 Neon (Low)"}

    stdout_ok = "\n".join(
        [
            json.dumps({"type": "init", "data": {"model": "Gemini 4 Neon (Low)"}}),
            json.dumps({"type": "result", "data": {"response": json.dumps([GOOD_REC]), "usage": {"total_tokens": 10}}}),
        ]
    )

    def mock_sp(cmd, stdin_data, env, cwd):
        calls["cmds"].append(cmd)
        return _MockProc(stdout=stdout_ok, stderr="", returncode=0)

    with pytest.warns(RuntimeWarning):
        runner = agy.AgyRunner(
            profile_root=tmp_path / "p",
            work_root=tmp_path / "w",
            model="gemini-3.8-flash-low",
            effort="low",
            model_discovery=fake_discovery,
        )
        report = runner.run_wave({"wave": "W1", "batches": batches}, out_dir, concurrency=2, mock_subprocess=mock_sp)

    assert calls["discovery"] == 1
    assert report["batches_ok"] == 2
    assert all("--effort" in c and "low" in c for c in calls["cmds"])
    meta = json.loads((out_dir / "article_W1_01.meta.json").read_text(encoding="utf-8"))
    assert meta["model_used"] == "gemini-4-neon-low"
    assert meta["requested_model"] == "gemini-3.8-flash-low"
    assert meta["model_fallback"]["fallback_used"] is True


def test_agy_runner_init_mismatch_fails(tmp_path):
    """Init trả về sai variant mô hình (High thay vì Low) phải bị từ chối với FATAL."""
    tp = tmp_path / "article_W1_01.task.json"
    tp.write_text(json.dumps({"a": [{"i": 0, "t": "T", "p": PARAS}]}), encoding="utf-8")
    out_dir = tmp_path / "out"
    stdout_bad = "\n".join(
        [
            json.dumps({"type": "init", "data": {"model": "Gemini 4 Hydrogen (High)"}}),
            json.dumps({"type": "result", "data": {"response": json.dumps([GOOD_REC]), "usage": {}}}),
        ]
    )
    runner = agy.AgyRunner(
        profile_root=tmp_path / "p",
        work_root=tmp_path / "w",
        model="gemini-4-hydrogen-low",
        model_discovery=lambda: agy.parse_agy_models(SAMPLE_AGY_MODELS_OUT),
    )
    res = runner.run_batch(
        "article_W1_01",
        tp,
        out_dir,
        core_text="CORE",
        mock_subprocess=lambda *a: _MockProc(stdout=stdout_bad, stderr="", returncode=0),
    )
    assert res.ok is False and res.status == "FATAL"
    assert "không khớp" in res.error_message


def test_breakers_model_invalid_and_provider_unavailable(tmp_path):
    """MODEL_INVALID và PROVIDER_UNAVAILABLE ngắt breaker ngay lần đầu, giữ nguyên FATAL và 503."""
    w_err = (
        'Tiến trình agy thất bại: error: invalid model selection (--model "gemini-3.8-flash-low"): '
        "model gemini-3.8-flash-low is not recognized as a known model"
    )
    assert br.classify(w_err) == br.MODEL_INVALID
    assert br.classify_batch("FATAL", w_err) == br.MODEL_INVALID
    assert br.classify("Lỗi khởi chạy tiến trình agy: [WinError 2] The system cannot find the file specified") == br.PROVIDER_UNAVAILABLE
    assert br.classify("503 Service Unavailable") == br.NETWORK
    assert br.classify("corrupt json task file") == br.FATAL

    store = OpsStore(tmp_path / "ops.db")
    b = br.Breakers(store, {})
    assert b.record("agy", br.FATAL) is None
    assert b.get("agy").state == "CLOSED"

    assert b.record("agy", br.MODEL_INVALID) == "opened"
    st = b.get("agy")
    assert st.state == "OPEN" and st.reopen_at is None and st.reason == br.MODEL_INVALID

    b.reset("agy")
    assert b.record("agy", br.PROVIDER_UNAVAILABLE) == "opened"
    st2 = b.get("agy")
    assert st2.state == "OPEN" and st2.reopen_at is None and st2.reason == br.PROVIDER_UNAVAILABLE


def test_article_run_model_override_propagation(tmp_path, monkeypatch, capsys):
    """article_run._resolve_runner và cmd_analyze truyền --model vào runner và tiêu đề."""
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(article_run, "TASK_DIR", tmp_path)
    monkeypatch.setattr(article_run, "OUT_DIR", tmp_path / "out")
    (tmp_path / "wave_WM1.json").write_text(json.dumps({"wave": "WM1", "batches": []}), encoding="utf-8")

    monkeypatch.setattr(agy, "discover_agy_models", lambda: {"gemini-4-neon-low": "Gemini 4 Neon (Low)"})
    args = argparse.Namespace(wave="WM1", runner="agy", model="gemini-4-neon-low", concurrency=1)
    rc = article_run.cmd_analyze(args)
    assert rc == 0
    captured = capsys.readouterr().out
    assert "AGY RUNNER (gemini-4-neon-low)" in captured


def test_prefix_adr0024_contract_and_sync_preset(tmp_path):
    """build_article_prefix đồng bộ đủ hằng số ADR 0024 và sync_preset giữ nguyên !!js và mode: ptc."""
    codes = tuple(c for c, _, _ in build_article_prefix.GROUP_CODES)
    assert codes == ac.GROUP_CODES

    text = build_article_prefix.build([])
    for code in (
        ac.EVENT_KIND_CODES
        + ac.HORIZON_CODES
        + ac.QF_METRIC_CODES
        + ac.SENTIMENT_CODES
        + ac.TIME_CODES
        + ac.ROLE_CODES
        + ac.ENTITY_POLARITY_CODES
    ):
        assert code in text
    assert "p_idx = -1" in text
    assert "Mọi khoá trong bảng đều bắt buộc, không có khoá nào khác" not in text

    preset_copy = tmp_path / "agent.cordis.yml"
    preset_copy.write_bytes(PRESET_PATH.read_bytes())
    assert build_article_prefix.sync_preset(text, preset_copy) is True
    ok, detail = compare_persona(text, preset_copy)
    assert ok, detail
    synced_raw = preset_copy.read_text(encoding="utf-8")
    assert "!!js " in synced_raw
    assert "mode: ptc" in synced_raw
    assert "agentOptions:" in synced_raw


def test_openrouter_runner_failover_on_429_404_empty_and_fast_fail_401(tmp_path, monkeypatch):
    """Kiểm tra OpenRouterRunner fallback sang openrouter/free khi 429/404/rỗng và fail fast khi 401."""
    assert orr.DEFAULT_MAX_TOKENS == 8192 and orr.DEFAULT_MAX_TOKENS >= 1000
    assert orr.DEFAULT_FALLBACK_MODELS == ("openrouter/free",)

    task = tmp_path / "article_W_01.task.json"
    task.write_text(
        json.dumps({"d": "2026-12-01", "n": 1, "a": [{"i": 0, "t": "T", "p": PARAS}]}, ensure_ascii=False),
        encoding="utf-8",
    )

    class _HttpResp:
        def __init__(self, status_code: int, content: str = "", text: str = ""):
            self.status_code = status_code
            self._content = content
            self.text = text

        def json(self):
            return {
                "choices": [{"message": {"content": self._content}}],
                "usage": {"total_tokens": 42},
            }

    # 1. HTTP 429 trên primary -> fallback sang openrouter/free
    seen_models: list[str] = []

    def fake_post_429(url, json=None, headers=None, timeout=None):
        model = json["model"]
        seen_models.append(model)
        if model == "stealth/space-bunny-alpha":
            return _HttpResp(429, text="rate limited")
        import json as _json
        return _HttpResp(200, content=_json.dumps([GOOD_REC], ensure_ascii=False))

    monkeypatch.setattr(orr.requests, "post", fake_post_429)
    runner = orr.OpenRouterRunner(api_key="k", retry_backoff_seconds=0.0)
    res = runner.run_batch("article_W_01", task, tmp_path / "out_429", max_attempts=2, force=True)
    assert res.ok is True
    assert res.model_used == "openrouter/free"
    assert seen_models == ["stealth/space-bunny-alpha", "stealth/space-bunny-alpha", "openrouter/free"]
    meta = json.loads((tmp_path / "out_429" / "article_W_01.meta.json").read_text(encoding="utf-8"))
    assert meta["model_used"] == "openrouter/free"
    assert meta["primary_model"] == "stealth/space-bunny-alpha"

    # 2. HTTP 404 trên primary -> nhảy ngay sang openrouter/free không retry sleep
    seen_404: list[str] = []

    def fake_post_404(url, json=None, headers=None, timeout=None):
        model = json["model"]
        seen_404.append(model)
        if model == "stealth/space-bunny-alpha":
            return _HttpResp(404, text="model not found")
        import json as _json
        return _HttpResp(200, content=_json.dumps([GOOD_REC], ensure_ascii=False))

    monkeypatch.setattr(orr.requests, "post", fake_post_404)
    res_404 = runner.run_batch("article_W_01", task, tmp_path / "out_404", max_attempts=2, force=True)
    assert res_404.ok is True and res_404.model_used == "openrouter/free"
    assert seen_404 == ["stealth/space-bunny-alpha", "openrouter/free"]

    # 3. HTTP 200 trả rỗng trên primary -> fallback sang openrouter/free
    def fake_post_empty(url, json=None, headers=None, timeout=None):
        if json["model"] == "stealth/space-bunny-alpha":
            return _HttpResp(200, content="")
        import json as _json
        return _HttpResp(200, content=_json.dumps([GOOD_REC], ensure_ascii=False))

    monkeypatch.setattr(orr.requests, "post", fake_post_empty)
    res_empty = runner.run_batch("article_W_01", task, tmp_path / "out_empty", force=True)
    assert res_empty.ok is True and res_empty.model_used == "openrouter/free"

    # 4. HTTP 401 -> fail fast không gọi fallback
    seen_401: list[str] = []

    def fake_post_401(url, json=None, headers=None, timeout=None):
        seen_401.append(json["model"])
        return _HttpResp(401, text="invalid api key")

    monkeypatch.setattr(orr.requests, "post", fake_post_401)
    res_401 = runner.run_batch("article_W_01", task, tmp_path / "out_401", force=True)
    assert res_401.ok is False and res_401.status == "FATAL"
    assert seen_401 == ["stealth/space-bunny-alpha"]
