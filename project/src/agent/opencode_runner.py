"""Run and orchestrate article analysis tasks through the OpenCode CLI."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.agent.article_contract import (
    EVENT_KIND_CODES,
    request_meta,
    result_meta,
    validate_response,
)
from src.core import paths
from src.core.staging import safe_atomic_write, safe_json_dump
from src.core.stdio import force_utf8_stdio

force_utf8_stdio()

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CORE_PATH = PROJECT_ROOT / "assets" / "prefix" / "ARTICLE_SYSTEM_CORE.md"

# Empirically benchmarked free-tier OpenCode models (2026-12-21, opencode v2.1.2).
# Reasoning-heavy models without a `#none` variant exceed batch timeouts on multi-article packets.
DEFAULT_MODEL = "opencode/hy4-flash-free#none"
FALLBACK_MODELS: list[str] = [
    "opencode/muse-ember-1.1-free",
    "opencode/nemotron-3.5-super-vl-free#none",
    "opencode/iceman-free",
]
MODEL_BATCH_CAPS: dict[str, int] = {
    "opencode/nemotron-3.5-super-vl-free#none": 25,
    "opencode/iceman-free": 15,
}
DEFAULT_TIMEOUT_SECONDS = 300
STARTUP_STAGGER_SECONDS = 2.5
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_STARTUP_LOCK = threading.Lock()
_LAST_LAUNCH_MONO = 0.0

_EK_CODES_TEXT = ", ".join(EVENT_KIND_CODES)

INSTRUCTION_GUARD = (
    "\n\n## QUY TẮC BẮT BUỘC:\n"
    "- Bạn là bộ xử lý JSON thuần túy (Prompt-in, JSON-out).\n"
    "- TUYỆT ĐỐI KHÔNG GỌI BẤT KỲ CÔNG CỤ NÀO.\n"
    "- Trả kết quả trực tiếp dưới dạng duy nhất là mảng JSON hợp lệ chứa các bản ghi phân tích.\n"
    "- Mã nhóm thực thể (e) BẮT BUỘC chỉ gồm đúng 1 trong 11 mã chuẩn (3 ký tự): "
    "TIC, COM, PER, FND, IDX, EXC, IND, GEO, THM, AST, INS. "
    "TUYỆT ĐỐI KHÔNG dùng tiền tố phân cấp cũ (như IND_GICS1, IND_GICS2, IND_GICS3, MACRO_GEO, MACRO_THEME).\n"
    "- Mảng luận điểm (k) BẮT BUỘC có từ 1 đến 4 mục ngắn gọn (tối đa 4 mục).\n"
    "- Mảng trích dẫn (c) BẮT BUỘC phải có từ 2 đến 4 chỉ số đoạn văn khác nhau (ví dụ: [0, 1] hoặc [1, 2]), "
    "nằm trong phạm vi mảng p của bài viết đó.\n"
    "- Trường hàm ý (im) BẮT BUỘC có độ dài tối thiểu 40 ký tự phân tích tác động dòng tiền hoặc rủi ro.\n"
    f"- Nếu có trường loại sự kiện (ek), BẮT BUỘC chọn đúng 1 mã trong: {_EK_CODES_TEXT}.\n"
)


def _classify_cli_error(combined_err: str) -> str:
    """Classify an OpenCode CLI failure text into a runner status class.

    Args:
        combined_err: Combined JSON error message and stderr output.

    Returns:
        One of AUTH, QUOTA, RETRYABLE, TIMEOUT, or FATAL.
    """
    low = (combined_err or "").lower()
    if any(tok in low for tok in (
        "401", "403", "unauthorized", "unauthenticated", "freetiererror",
        "please sign in", "login required", "not logged in", "invalid api key",
    )):
        return "AUTH"
    if any(tok in low for tok in (
        "429", "resource_exhausted", "quota", "rate limit", "rate_limit",
        "free usage limit", "usage limit reached", "opencode go",
    )):
        return "QUOTA"
    if any(tok in low for tok in ("timeout", "timed out")):
        return "TIMEOUT"
    if any(tok in low for tok in (
        "standalone server exited", "socket connection was closed", "connection reset",
        "connection refused", "econnreset", "502", "503", "504", "bad gateway",
        "unavailable", "variant unavailable", "model not found", "no-route",
    )):
        return "RETRYABLE"
    return "FATAL"


def _is_standalone_boot_race(combined_err: str) -> bool:
    """Report whether an error came from a concurrent `--standalone` server boot race.

    Args:
        combined_err: Combined JSON error message and stderr output.

    Returns:
        True when retrying the same model after a short delay is expected to succeed.
    """
    low = (combined_err or "").lower()
    return "standalone server exited before reporting ready" in low


def _load_configured_models() -> list[str]:
    """Load optional OpenCode model ordering from environment or `config/ops.yaml`.

    Returns:
        Non-empty ordered list of model identifiers, or empty when no override is configured.
    """
    env_models = os.environ.get("OPENCODE_MODELS", "").strip()
    if env_models:
        parsed = [m.strip() for m in env_models.split(",") if m.strip()]
        if parsed:
            return parsed
    try:
        from src.ops.config import load_config

        cfg = load_config()
        raw = (cfg.get("wave") or {}).get("opencode_models")
        if isinstance(raw, list):
            parsed = [str(m).strip() for m in raw if str(m).strip()]
            if parsed:
                return parsed
    except Exception:  # noqa: BLE001 — optional config read must not break runner init
        pass
    return []


@dataclass
class OpencodeExecutionResult:
    """Result of running one article batch through the OpenCode CLI.

    Attributes:
        ok: Whether the run met the requirements.
        batch_id: Batch identifier.
        status: Status class (OK, PARTIAL, QUOTA, AUTH, RETRYABLE, FATAL, TIMEOUT).
        records: Records extracted successfully.
        usage: Token usage information.
        latency_seconds: Run time in seconds.
        error_message: Detailed error message, if any.
    """

    ok: bool
    batch_id: str
    status: str
    records: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    latency_seconds: float = 0.0
    error_message: str = ""


def resolve_opencode() -> str:
    """Find the absolute path of the OpenCode binary in the system environment.

    Returns:
        Path to the opencode executable, or the fallback string 'opencode'.
    """
    explicit = os.environ.get("OPENCODE_BIN")
    if explicit and Path(explicit).exists():
        return explicit
    local_app = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    known_paths = [
        local_app / "opencode-cli" / "opencode.exe",
        Path.home() / "AppData" / "Roaming" / "npm" / "node_modules" / "@opencode" / "cli-windows-x64" / "bin" / "opencode.exe",
        local_app / "opencode" / "OpenCode.exe",
    ]
    for p in known_paths:
        if p.exists():
            return str(p)
    found = shutil.which("opencode")
    if found:
        return found
    return "opencode"


class OpencodeRunner:
    """Orchestrate and run cognitive task packets through the headless OpenCode CLI.

    Attributes:
        model: Primary model identifier.
        fallback_models: Ordered backup models tried when the primary fails or hits limits.
        timeout_seconds: Maximum time for one call.
        core_text: Canonical system prefix text.
        opencode_bin: Path of the OpenCode binary.
        stagger_seconds: Minimum spacing between concurrent standalone launches.
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        fallback_models: list[str] | None = None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        core_text: str | None = None,
        opencode_bin: str | None = None,
        stagger_seconds: float = STARTUP_STAGGER_SECONDS,
    ):
        """Initialize the OpencodeRunner with a model cascade and the system prefix.

        Args:
            model: Primary model name; None uses configured override or DEFAULT_MODEL.
            fallback_models: Explicit fallback model list; None uses configured or default list.
            timeout_seconds: Maximum time to wait for the response of each batch.
            core_text: Full system prefix text; None loads ARTICLE_SYSTEM_CORE.md.
            opencode_bin: Explicit path of the opencode binary, if any.
            stagger_seconds: Minimum delay between launching concurrent standalone servers.
        """
        configured = _load_configured_models() if (model is None and fallback_models is None) else []
        if configured:
            self.model = configured[0]
            self.fallback_models = configured[1:]
        else:
            self.model = model or DEFAULT_MODEL
            self.fallback_models = list(FALLBACK_MODELS if fallback_models is None else fallback_models)
        self.timeout_seconds = timeout_seconds
        self.opencode_bin = opencode_bin or resolve_opencode()
        self.stagger_seconds = max(0.0, float(stagger_seconds))

        if core_text is not None:
            self.core_text = core_text
        elif CORE_PATH.exists():
            self.core_text = CORE_PATH.read_text(encoding="utf-8")
        else:
            self.core_text = (
                "Bạn là chuyên viên phân tích tài chính cấp cao. "
                "Đọc packet và trả lời bằng một mảng JSON duy nhất theo chuẩn v2-lean: "
                '[{"i":"0","e":[["chuỗi","NHÓM"]],"s":"tóm tắt","k":["luận điểm"],"im":"hàm ý >=40 ký tự","sn":"pos|neg|neu","ts":"urg|today|week|month|arch","c":[0,2]}]'
            )

    def _eligible_models(self, n_articles: int) -> list[str]:
        """Select the ordered model cascade eligible for a batch of size `n_articles`.

        Args:
            n_articles: Number of articles in the current batch.

        Returns:
            Deduplicated ordered list of models capable of handling `n_articles`.
        """
        ordered = list(dict.fromkeys([self.model, *self.fallback_models]))
        eligible = [m for m in ordered if MODEL_BATCH_CAPS.get(m, 9999) >= n_articles]
        return eligible or ordered[:2]

    def _space_launch(self) -> None:
        """Space concurrent standalone launches to avoid OpenCode server startup races."""
        global _LAST_LAUNCH_MONO
        if self.stagger_seconds <= 0:
            return
        with _STARTUP_LOCK:
            now = time.monotonic()
            wait = self.stagger_seconds - (now - _LAST_LAUNCH_MONO)
            if wait > 0:
                time.sleep(wait)
            _LAST_LAUNCH_MONO = time.monotonic()

    def run_batch(
        self,
        batch_id: str,
        task_path: Path,
        out_dir: Path,
        max_attempts: int | None = None,
        force: bool = False,
    ) -> OpencodeExecutionResult:
        """Run one batch and record an `agent` span when the daemon trace context exists.

        Args:
            batch_id: Batch identifier.
            task_path: Path of the input task.json file.
            out_dir: Directory that receives the output files.
            max_attempts: Maximum number of model attempts; None walks the full eligible cascade.
            force: Rerun even if the batch already has an output.

        Returns:
            OpencodeExecutionResult with the result and detailed metrics.
        """
        from src.ops import trace as tracing

        parent = os.environ.get(tracing.ENV_PARENT)
        with tracing.span(f"lô {batch_id}", "agent", "article-processor",
                          span_id=f"{parent}/{batch_id}" if parent else None,
                          batch=batch_id, model=self.model, entrypoint="opencode run --standalone",
                          input_ref=str(task_path)) as sp:
            res = self._run_batch_impl(batch_id, task_path, out_dir, max_attempts, force)
            sp.set(runner_status=res.status, items=len(res.records), usage=res.usage,
                   latency_s=round(res.latency_seconds, 2),
                   error=(res.error_message or "")[:200], tool_invoked=False,
                   denied_actions=False,
                   output_ref=str(out_dir / f"{batch_id}.output.json") if res.records else None)
            if res.status == "PARTIAL":
                sp.status = "partial"
            elif res.status == "TIMEOUT":
                sp.status = "timeout"
            elif not res.ok:
                sp.status = "fail"
            return res

    def _run_batch_impl(
        self,
        batch_id: str,
        task_path: Path,
        out_dir: Path,
        max_attempts: int | None = None,
        force: bool = False,
    ) -> OpencodeExecutionResult:
        """Analyze one article batch through the OpenCode CLI and write the results to disk.

        Args:
            batch_id: Batch identifier.
            task_path: Path of the input packet file (.task.json).
            out_dir: Directory that receives the output files.
            max_attempts: Maximum number of model attempts; None uses the full eligible cascade.
            force: Rerun even if the batch already has an output.

        Returns:
            Detailed execution result.
        """
        out_file = out_dir / f"{batch_id}.output.json"
        meta_file = out_dir / f"{batch_id}.meta.json"
        if not force and out_file.exists():
            try:
                cached_recs = json.loads(out_file.read_text(encoding="utf-8"))
                if isinstance(cached_recs, list) and len(cached_recs) > 0:
                    meta_info: dict[str, Any] = {}
                    if meta_file.exists():
                        try:
                            meta_info = json.loads(meta_file.read_text(encoding="utf-8"))
                        except Exception:
                            meta_info = {}
                    return OpencodeExecutionResult(
                        ok=True,
                        batch_id=batch_id,
                        status=meta_info.get("status", "OK"),
                        records=cached_recs,
                        usage=meta_info.get("usage", {}),
                        latency_seconds=meta_info.get("latency_seconds", 0.0),
                        error_message="",
                    )
            except Exception:
                pass

        out_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.time()

        try:
            task_content = task_path.read_text(encoding="utf-8")
            task_data = json.loads(task_content)
            packet_items = task_data.get("a", [])
        except Exception as exc:
            return OpencodeExecutionResult(
                ok=False,
                batch_id=batch_id,
                status="FATAL",
                error_message=f"Lỗi đọc tệp task packet: {exc}",
            )

        n_expected = len(packet_items)
        if n_expected == 0:
            return OpencodeExecutionResult(
                ok=True,
                batch_id=batch_id,
                status="OK",
                records=[],
                error_message="Gói công việc rỗng",
            )

        prompt_payload = (
            f"{self.core_text}{INSTRUCTION_GUARD}\n\n"
            f"## DỮ LIỆU ĐẦU VÀO:\n{task_content}\n\n"
            "CHỈ TRẢ VỀ DUY NHẤT MẢNG JSON HỢP LỆ THEO CHUẨN V2-LEAN:\n"
        )

        models_to_try = self._eligible_models(n_expected)
        if max_attempts is not None:
            models_to_try = models_to_try[: max(1, int(max_attempts))]

        last_error = ""
        valid_recs: list[dict[str, Any]] = []
        domain_errors: list[str] = []
        contract_meta: dict[str, Any] = {}
        usage_data: dict[str, int] = {}
        model_used = self.model
        failure_classes: list[str] = []

        for idx, current_model in enumerate(models_to_try):
            model_used = current_model
            boot_retries = 0

            while True:
                work_dir = Path(tempfile.mkdtemp(prefix=f"oc_{batch_id}_"))
                try:
                    self._space_launch()
                    cmd = [
                        self.opencode_bin,
                        "run",
                        "--standalone",
                        "--format",
                        "json",
                        "-m",
                        current_model,
                    ]
                    run_kwargs: dict[str, Any] = {
                        "input": prompt_payload,
                        "capture_output": True,
                        "text": True,
                        "encoding": "utf-8",
                        "errors": "replace",
                        "cwd": str(work_dir),
                        "timeout": self.timeout_seconds,
                    }
                    if os.name == "nt" and _CREATE_NO_WINDOW:
                        run_kwargs["creationflags"] = _CREATE_NO_WINDOW
                    proc = subprocess.run(cmd, **run_kwargs)
                except subprocess.TimeoutExpired:
                    last_error = f"Quá thời gian thực thi {self.timeout_seconds}s với mô hình {current_model}"
                    failure_classes.append("TIMEOUT")
                    break
                except Exception as exc:
                    last_error = f"Lỗi gọi tiến trình opencode: {exc}"
                    failure_classes.append("FATAL")
                    break
                finally:
                    shutil.rmtree(work_dir, ignore_errors=True)

                stdout_text = proc.stdout or ""
                stderr_text = proc.stderr or ""
                return_code = proc.returncode

                extracted_text = ""
                error_msg = ""
                for line in stdout_text.splitlines():
                    line_str = line.strip()
                    if not line_str.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line_str)
                        ev_type = ev.get("type")
                        if ev_type == "text":
                            part = ev.get("part", {})
                            extracted_text += part.get("text", "")
                        elif ev_type == "step_finish":
                            part = ev.get("part", {})
                            tokens_info = part.get("tokens", {})
                            if tokens_info:
                                usage_data = {
                                    "prompt_tokens": usage_data.get("prompt_tokens", 0) + int(tokens_info.get("input", 0) or 0),
                                    "completion_tokens": usage_data.get("completion_tokens", 0) + int(tokens_info.get("output", 0) or 0),
                                    "total_tokens": usage_data.get("total_tokens", 0) + int(tokens_info.get("total", 0) or 0),
                                }
                        elif ev_type == "error":
                            err_data = ev.get("error", {})
                            error_msg = (
                                (err_data.get("data") or {}).get("message")
                                or err_data.get("message")
                                or str(err_data)
                            )
                    except json.JSONDecodeError:
                        continue

                if return_code != 0 or error_msg:
                    combined_err = f"{error_msg} {stderr_text}".strip()
                    if _is_standalone_boot_race(combined_err) and boot_retries < 1:
                        boot_retries += 1
                        time.sleep(2.0)
                        continue
                    err_cls = _classify_cli_error(combined_err)
                    failure_classes.append(err_cls)
                    last_error = f"Mô hình {current_model} trả lỗi (code {return_code}): {combined_err[:200]}"
                    if err_cls == "QUOTA" and idx < len(models_to_try) - 1:
                        time.sleep(2.0)
                    break

                if extracted_text:
                    cleaned_text = extracted_text.strip()
                    if cleaned_text.startswith("```"):
                        lines = cleaned_text.splitlines()
                        if lines and lines[0].startswith("```"):
                            lines = lines[1:]
                        if lines and lines[-1].startswith("```"):
                            lines = lines[:-1]
                        cleaned_text = "\n".join(lines).strip()

                    parsed = validate_response(cleaned_text, packet_items)
                    valid_recs = list(parsed.records.values())
                    contract_meta = result_meta(parsed)
                    domain_errors = contract_meta.get("domain_errors", [])

                    if valid_recs:
                        break
                    domain_err_str = "; ".join(domain_errors) if domain_errors else ""
                    last_error = f"Bản ghi không đạt hợp đồng: {domain_err_str}".strip()
                    failure_classes.append("FATAL")
                    break

                last_error = f"Mô hình {current_model} không trả về nội dung text. Stderr: {stderr_text[:150]}"
                failure_classes.append("RETRYABLE")
                break

            if valid_recs:
                break

        latency = round(time.time() - t0, 2)
        n_valid = len(valid_recs)

        if n_valid == 0:
            fail_status = "FATAL"
            for candidate in ("AUTH", "QUOTA", "RETRYABLE", "TIMEOUT", "FATAL"):
                if candidate in failure_classes:
                    fail_status = candidate
                    break
            return OpencodeExecutionResult(
                ok=False,
                batch_id=batch_id,
                status=fail_status,
                latency_seconds=latency,
                error_message=last_error or "Không trích xuất được bản ghi hợp lệ nào sau các lần thử",
            )

        safe_atomic_write(out_file, json.dumps(valid_recs, ensure_ascii=False, indent=1))

        if not usage_data:
            usage_data = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        meta_info = {
            "batch_id": batch_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            **request_meta(
                "opencode-native",
                model_used,
                sampling={"temperature": 0.1, "max_tokens": 32000},
                prefix_sha256=hashlib.sha256(self.core_text.encode("utf-8")).hexdigest(),
            ),
            "items_expected": n_expected,
            "items_valid": n_valid,
            "latency_seconds": latency,
            "usage": usage_data,
            "status": "OK" if n_valid >= n_expected else "PARTIAL",
            **contract_meta,
        }
        safe_json_dump(meta_info, meta_file)

        status = "OK" if n_valid >= n_expected else "PARTIAL"
        return OpencodeExecutionResult(
            ok=True,
            batch_id=batch_id,
            status=status,
            records=valid_recs,
            usage=usage_data,
            latency_seconds=latency,
            error_message="; ".join(domain_errors) if domain_errors else "",
        )

    def run_wave(
        self,
        manifest_data: dict[str, Any],
        out_dir: Path,
        *,
        concurrency: int = 2,
        force: bool = False,
    ) -> dict[str, Any]:
        """Run all article batches of a wave in parallel.

        Args:
            manifest_data: Content of the manifest file wave_<wave>.json.
            out_dir: Directory that receives the output files.
            concurrency: Maximum number of parallel threads.
            force: Rerun even if a batch already has an output.

        Returns:
            Summary report of the whole wave.
        """
        batches = manifest_data.get("batches", [])
        wave = manifest_data.get("wave", "unknown")
        results: list[OpencodeExecutionResult] = []

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, concurrency)) as executor:
            future_to_batch = {}
            for b in batches:
                bid = b["batch_id"]
                task_file_str = b.get("path") or b.get("packet_file") or b.get("task_file")
                if not task_file_str:
                    task_file_str = str(paths.article_packets_dir() / f"{bid}.task.json")
                tpath = paths.resolve_data_path(task_file_str)
                future = executor.submit(self.run_batch, bid, tpath, out_dir, None, force)
                future_to_batch[future] = bid

            for future in concurrent.futures.as_completed(future_to_batch):
                bid = future_to_batch[future]
                try:
                    res = future.result()
                    results.append(res)
                except Exception as exc:
                    results.append(
                        OpencodeExecutionResult(
                            ok=False,
                            batch_id=bid,
                            status="FATAL",
                            error_message=f"Lỗi luồng: {exc}",
                        )
                    )

        n_ok = sum(1 for r in results if r.ok)
        total_items = sum(len(r.records) for r in results)
        total_tokens = sum(r.usage.get("total_tokens", 0) for r in results)

        return {
            "wave": wave,
            "batches_total": len(batches),
            "batches_ok": n_ok,
            "items_extracted": total_items,
            "total_tokens": total_tokens,
            "results": [
                {
                    "batch_id": r.batch_id,
                    "status": r.status,
                    "ok": r.ok,
                    "items": len(r.records),
                    "error": r.error_message,
                }
                for r in results
            ],
        }
