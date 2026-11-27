"""Benchmark next-generation Gemini models in isolation and evaluate promotion gates."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.agent.agy_runner import CORE_PATH, AgyRunner, resolve_agy  # noqa: E402
from src.agent.article_contract import MIN_CITATION_CHARS  # noqa: E402
from src.agent.distill import distill  # noqa: E402
from src.agent.model_policy import (  # noqa: E402
    active_profile,
    estimate_api_cost_usd,
    evaluate_promotion_gate,
    load_model_policy,
    resolve_model,
    validate_model_for_role,
    verify_cross_family,
)
from src.agent.silver_source import read_silver_text  # noqa: E402
from src.core import paths  # noqa: E402
from src.core.stdio import force_utf8_stdio  # noqa: E402

force_utf8_stdio()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LIVE_DATA_ROOT = Path(r"C:\data\news-scape")
DEFAULT_ARMS = (
    "gemini-3.8-flash-low:50",
    "gemini-3.8-flash-low:25",
    "gemini-4-hydrogen-low:25",
    "gemini-4-hydrogen-medium:25",
)


def parse_arm_spec(spec: str) -> tuple[str, int]:
    """Parse an arm spec `<model>:<batch_size>` into a validated tuple.

    Args:
        spec: String in the form `model:batch_size`, such as `gemini-4-hydrogen-low:25`.

    Returns:
        Pair of `(model_id, batch_size)`.

    Raises:
        ValueError: If the format is malformed or batch size is not positive.
    """
    if ":" not in spec:
        raise ValueError(f"Invalid arm spec {spec!r}; expected '<model>:<batch_size>'")
    model, raw_batch = spec.rsplit(":", 1)
    model = model.strip()
    if not model:
        raise ValueError(f"Empty model name in arm spec {spec!r}")
    try:
        batch_size = int(raw_batch.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid batch size in arm spec {spec!r}") from exc
    if batch_size < 1 or batch_size > 100:
        raise ValueError(f"Batch size must be between 1 and 100, got {batch_size}")
    return model, batch_size


def assert_safe_output_dir(out_dir: Path, live_roots: tuple[Path, ...] | None = None) -> Path:
    """Ensure benchmark output never writes inside a live operational data directory.

    Args:
        out_dir: Proposed benchmark output directory.
        live_roots: Live data directories that must not contain `out_dir`.

    Returns:
        Resolved output path.

    Raises:
        ValueError: If `out_dir` is inside a live operational data root.
    """
    resolved = out_dir.resolve()
    roots = live_roots or (paths.data_root().resolve(), DEFAULT_LIVE_DATA_ROOT.resolve())
    for root in roots:
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        raise ValueError(
            f"Refusing to write benchmark output under live data root {root}: {resolved}"
        )
    return resolved


def check_live_breaker(ops_db: Path, *, provider: str = "agy") -> tuple[bool, str]:
    """Read live `ops.db` in read-only mode to verify the provider breaker is CLOSED.

    Args:
        ops_db: Path to `ops.db`.
        provider: Provider identifier to check.

    Returns:
        Pair `(ok, detail)`. Returns `(True, ...)` when `ops.db` does not exist.
    """
    if not ops_db.exists():
        return True, f"ops.db absent at {ops_db}; skipped live breaker check"
    conn = sqlite3.connect(f"file:{ops_db}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT state, consecutive_failures, last_class FROM provider_breakers WHERE provider = ?",
            (provider,),
        ).fetchone()
        active = conn.execute(
            "SELECT wave_id, status, step FROM ops_waves "
            "WHERE status NOT IN ('DONE', 'FAILED', 'CANCELLED', 'PARKED') "
            "ORDER BY opened_at DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()

    if row and str(row[0]).upper() != "CLOSED":
        return False, f"breaker {provider}={row[0]} (failures={row[1]}, class={row[2]})"
    if active:
        return True, f"breaker {provider}=CLOSED (note: live wave {active[0]} currently {active[1]}/{active[2]})"
    return True, f"breaker {provider}=CLOSED, no active wave"


def list_agy_models() -> list[str]:
    """Return the list of model identifiers advertised by the local `agy` CLI.

    Returns:
        List of model identifiers; empty if `agy models` cannot be reached.
    """
    try:
        proc = subprocess.run(
            [resolve_agy(), "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except Exception:  # noqa: BLE001 — diagnostic probe should degrade cleanly
        return []
    models: list[str] = []
    for line in (proc.stdout or "").splitlines():
        token = line.strip().split("\t", 1)[0].strip()
        if token and not token.startswith("Fetching"):
            models.append(token)
    return models


def _split_paragraphs(body: str) -> list[str]:
    """Extract verbatim packet paragraphs using the same distillation path as Article Lane.

    Args:
        body: Normalized article text.

    Returns:
        List of verbatim paragraph strings capped under the line-length limit.
    """
    return [p for p in distill(body, max_tokens=0) if isinstance(p, str) and p.strip()]


def load_stratified_sample(
    monocle_db: Path,
    *,
    limit: int = 50,
    lookback_days: int = 14,
) -> list[dict[str, Any]]:
    """Sample recent non-thin articles from `monocle.db` (read-only), stratified by domain.

    Args:
        monocle_db: Path to the SQLite articles database (opened strictly `mode=ro`).
        limit: Target number of articles to sample.
        lookback_days: Number of recent calendar days to pull candidates from.

    Returns:
        List of normalized sample records `{article_id, domain, published_at, title, paragraphs}`.

    Raises:
        FileNotFoundError: If `monocle_db` does not exist.
    """
    if not monocle_db.exists():
        raise FileNotFoundError(f"Database not found: {monocle_db}")

    conn = sqlite3.connect(f"file:{monocle_db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT url_title_hash AS article_id,
                   source_domain AS domain,
                   title,
                   content_text,
                   COALESCE(published_at, fetched_at) AS pub_ts
            FROM articles
            WHERE COALESCE(published_at, fetched_at) >= datetime('now', ?)
              AND title IS NOT NULL AND length(trim(title)) >= 10
            ORDER BY COALESCE(published_at, fetched_at) DESC
            LIMIT ?
            """,
            (f"-{lookback_days} days", max(limit * 8, 400)),
        ).fetchall()
    finally:
        conn.close()

    by_domain: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        aid = str(row["article_id"] or "")
        dom = str(row["domain"] or "unknown")
        pub_ts = str(row["pub_ts"] or "")
        silver_text = read_silver_text(dom, pub_ts, aid)
        body = silver_text or row["content_text"] or ""
        if len(body.strip()) < MIN_CITATION_CHARS * 2:
            continue
        paragraphs = _split_paragraphs(body)
        eligible = [p for p in paragraphs if len(p) >= MIN_CITATION_CHARS]
        if len(eligible) < 2:
            continue
        by_domain[dom].append(
            {
                "article_id": aid,
                "domain": dom,
                "published_at": pub_ts,
                "title": str(row["title"]).strip(),
                "paragraphs": paragraphs,
            }
        )

    total_pool = sum(len(v) for v in by_domain.values())
    if total_pool == 0:
        return []

    # Proportional allocation by domain with round-robin top-up.
    picked: list[dict[str, Any]] = []
    used_per_domain: dict[str, int] = {}
    domains = sorted(by_domain, key=lambda d: len(by_domain[d]), reverse=True)
    for dom in domains:
        quota = max(1, round(limit * len(by_domain[dom]) / total_pool))
        take = min(quota, len(by_domain[dom]), max(0, limit - len(picked)))
        picked.extend(by_domain[dom][:take])
        used_per_domain[dom] = take

    while len(picked) < limit:
        added = False
        for dom in domains:
            idx = used_per_domain.get(dom, 0)
            if idx < len(by_domain[dom]) and len(picked) < limit:
                picked.append(by_domain[dom][idx])
                used_per_domain[dom] = idx + 1
                added = True
        if not added:
            break

    return picked[:limit]


def build_arm_packets(
    sample: list[dict[str, Any]],
    *,
    arm_tag: str,
    batch_size: int,
    task_dir: Path,
) -> list[dict[str, Any]]:
    """Write `.task.json` and `.map.json` files for one benchmark arm.

    Args:
        sample: Stratified article sample list.
        arm_tag: Filesystem-safe identifier for the arm.
        batch_size: Maximum articles per packet.
        task_dir: Isolated directory for packet files.

    Returns:
        List of batch descriptor dicts `{batch_id, task_path, map_path, article_ids}`.
    """
    task_dir.mkdir(parents=True, exist_ok=True)
    batches: list[dict[str, Any]] = []
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for b_idx, start in enumerate(range(0, len(sample), batch_size), start=1):
        chunk = sample[start : start + batch_size]
        batch_id = f"article_{arm_tag}_{b_idx:02d}"
        items = [
            {"i": local_i, "t": art["title"], "p": art["paragraphs"]}
            for local_i, art in enumerate(chunk)
        ]
        packet = {"d": today_str, "n": len(items), "a": items}
        mapping = {
            "batch_id": batch_id,
            "index": {str(local_i): art["article_id"] for local_i, art in enumerate(chunk)},
        }
        task_path = task_dir / f"{batch_id}.task.json"
        map_path = task_dir / f"{batch_id}.map.json"
        # Use indent=1 matching Article Lane line-length discipline.
        task_path.write_text(json.dumps(packet, ensure_ascii=False, indent=1), encoding="utf-8")
        map_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
        batches.append(
            {
                "batch_id": batch_id,
                "task_path": task_path,
                "map_path": map_path,
                "article_ids": [art["article_id"] for art in chunk],
            }
        )
    return batches


def compute_inter_arm_agreement(
    arm_records: dict[str, dict[str, Any]],
    baseline_records: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Compare semantic outputs of a candidate arm against the baseline arm on shared articles.

    Args:
        arm_records: Candidate records keyed by `article_id`.
        baseline_records: Baseline records keyed by `article_id`.

    Returns:
        Agreement metrics dict (`shared`, `agree_sn`, `agree_ts`, `agree_ek`, `tic_f1`,
        `avg_entities`, `median_im_chars`).
    """
    shared_ids = sorted(set(arm_records) & set(baseline_records))
    if not shared_ids:
        return {
            "shared": 0,
            "agree_sn": 0.0,
            "agree_ts": 0.0,
            "agree_ek": 0.0,
            "tic_f1": 0.0,
            "avg_entities": 0.0,
            "median_im_chars": 0,
        }

    hit_sn = hit_ts = hit_ek = ek_total = 0
    tp = fp = fn = 0
    ent_counts: list[int] = []
    im_lens: list[int] = []

    for aid in shared_ids:
        c_rec = arm_records[aid]
        b_rec = baseline_records[aid]
        if c_rec.get("sn") == b_rec.get("sn"):
            hit_sn += 1
        if c_rec.get("ts") == b_rec.get("ts"):
            hit_ts += 1
        if "ek" in c_rec and "ek" in b_rec:
            ek_total += 1
            if c_rec["ek"] == b_rec["ek"]:
                hit_ek += 1
        c_tics = {s.upper() for s, g in (c_rec.get("e") or []) if g == "TIC"}
        b_tics = {s.upper() for s, g in (b_rec.get("e") or []) if g == "TIC"}
        tp += len(c_tics & b_tics)
        fp += len(c_tics - b_tics)
        fn += len(b_tics - c_tics)
        ent_counts.append(len(c_rec.get("e") or []))
        im_lens.append(len(str(c_rec.get("im") or "")))

    denom = 2 * tp + fp + fn
    return {
        "shared": len(shared_ids),
        "agree_sn": round(hit_sn / len(shared_ids), 4),
        "agree_ts": round(hit_ts / len(shared_ids), 4),
        "agree_ek": round(hit_ek / ek_total, 4) if ek_total else None,
        "tic_f1": round((2 * tp / denom), 4) if denom else 1.0,
        "avg_entities": round(sum(ent_counts) / len(ent_counts), 2),
        "median_im_chars": int(statistics.median(im_lens)) if im_lens else 0,
    }


def run_arm(
    model: str,
    batch_size: int,
    sample: list[dict[str, Any]],
    out_root: Path,
    *,
    ops_db: Path | None = None,
    timeout_seconds: int = 360,
    policy: dict[str, Any] | None = None,
    runner_factory: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Execute one benchmark arm across all packets and aggregate detailed metrics.

    Args:
        model: Model identifier to benchmark.
        batch_size: Packet size for this arm.
        sample: Stratified article sample list.
        out_root: Isolated temporary output directory.
        ops_db: Optional live `ops.db` path checked before every batch.
        timeout_seconds: Per-batch timeout for `AgyRunner`.
        policy: Loaded model policy dictionary.
        runner_factory: Optional factory returning a runner with `run_batch` (for tests).

    Returns:
        Pair `(arm_summary_dict, records_by_article_id)`.
    """
    warnings = validate_model_for_role(model, "article_processor_v2", policy)
    safe_slug = model.replace("/", "_").replace(":", "_").replace(".", "_")
    arm_tag = f"B_{safe_slug}_b{batch_size}"
    arm_dir = out_root / arm_tag
    task_dir = arm_dir / "tasks"
    out_dir = arm_dir / "outputs"
    out_dir.mkdir(parents=True, exist_ok=True)

    batches = build_arm_packets(sample, arm_tag=arm_tag, batch_size=batch_size, task_dir=task_dir)
    if runner_factory is not None:
        runner = runner_factory(model=model, profile_root=arm_dir / "profiles", work_root=arm_dir / "work")
    else:
        runner = AgyRunner(
            profile_root=arm_dir / "profiles",
            work_root=arm_dir / "work",
            model=model,
            timeout_seconds=timeout_seconds,
        )

    records_by_aid: dict[str, dict[str, Any]] = {}
    batch_reports: list[dict[str, Any]] = []
    err_counter: Counter[str] = Counter()
    tot_in = tot_cache = tot_out = tot_think = tot_tok = 0
    tot_lat = 0.0
    tot_valid = tot_items = tot_domain_errs = 0
    b_ok = b_part = b_fail = 0
    aborted_reason = ""

    for b in batches:
        if ops_db is not None:
            ok_br, detail_br = check_live_breaker(ops_db)
            if not ok_br:
                aborted_reason = f"Live safety stop: {detail_br}"
                break

        res = runner.run_batch(b["batch_id"], b["task_path"], out_dir)
        usage = res.usage or {}
        tot_in += int(usage.get("input_tokens", 0))
        tot_cache += int(usage.get("cache_read_tokens", 0))
        tot_out += int(usage.get("output_tokens", 0))
        tot_think += int(usage.get("thinking_tokens", 0))
        tot_tok += int(usage.get("total_tokens", 0))
        tot_lat += float(res.latency_seconds or 0.0)
        tot_items += len(b["article_ids"])
        tot_valid += len(res.records)

        if res.status == "OK":
            b_ok += 1
        elif res.status == "PARTIAL":
            b_part += 1
        else:
            b_fail += 1

        meta_path = out_dir / f"{b['batch_id']}.meta.json"
        domain_errs: list[str] = []
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                domain_errs = list(meta.get("domain_errors") or [])
            except (OSError, ValueError):
                domain_errs = []
        tot_domain_errs += len(domain_errs)
        for line in domain_errs:
            if ":" in line:
                for code in line.split(":", 1)[1].split(","):
                    err_counter[code.strip().split(":")[0]] += 1

        for rec in res.records:
            local_i = rec.get("i")
            if isinstance(local_i, int) and 0 <= local_i < len(b["article_ids"]):
                records_by_aid[b["article_ids"][local_i]] = rec

        batch_reports.append(
            {
                "batch_id": b["batch_id"],
                "status": res.status,
                "items_total": len(b["article_ids"]),
                "items_valid": len(res.records),
                "latency_s": round(float(res.latency_seconds or 0.0), 2),
                "usage": usage,
                "error": res.error_message[:200],
            }
        )

    # Separate unreturned (truncated/dropped) items from returned records that failed validation.
    unreturned_ids = max(0, tot_items - tot_valid - tot_domain_errs)
    valid_rate = (tot_valid / tot_items) if tot_items else 0.0
    missing_rate = (unreturned_ids / tot_items) if tot_items else 1.0
    domain_err_rate = (tot_domain_errs / tot_items) if tot_items else 0.0
    tok_per_valid = round(tot_tok / tot_valid, 1) if tot_valid else 0.0
    lat_per_art = round(tot_lat / tot_items, 2) if tot_items else 0.0
    scale_1k = (1000.0 / tot_valid) if tot_valid else 0.0

    usd_promo = estimate_api_cost_usd(
        model,
        input_tokens=round(tot_in * scale_1k),
        cached_input_tokens=round(tot_cache * scale_1k),
        output_tokens=round(tot_out * scale_1k),
        thinking_tokens=round(tot_think * scale_1k),
        thinking_included_in_output=True,
        use_post_cliff_pricing=False,
        policy=policy,
    )
    usd_2027 = estimate_api_cost_usd(
        model,
        input_tokens=round(tot_in * scale_1k),
        cached_input_tokens=round(tot_cache * scale_1k),
        output_tokens=round(tot_out * scale_1k),
        thinking_tokens=round(tot_think * scale_1k),
        thinking_included_in_output=True,
        use_post_cliff_pricing=True,
        policy=policy,
    )

    summary = {
        "arm": f"{model}:{batch_size}",
        "model": model,
        "batch_size": batch_size,
        "warnings": warnings,
        "aborted_reason": aborted_reason,
        "batches_total": len(batch_reports),
        "batches_ok": b_ok,
        "batches_partial": b_part,
        "batches_failed": b_fail,
        "items_total": tot_items,
        "items_valid": tot_valid,
        "missing_ids": unreturned_ids,
        "valid_rate": round(valid_rate, 4),
        "missing_rate": round(missing_rate, 4),
        "domain_errors": tot_domain_errs,
        "domain_error_rate": round(domain_err_rate, 4),
        "top_error_codes": dict(err_counter.most_common(8)),
        "input_tokens": tot_in,
        "cache_read_tokens": tot_cache,
        "output_tokens": tot_out,
        "thinking_tokens": tot_think,
        "thinking_share_of_output": round(tot_think / tot_out, 4) if tot_out else 0.0,
        "total_tokens": tot_tok,
        "tokens_per_valid": tok_per_valid,
        "latency_total_s": round(tot_lat, 2),
        "latency_per_article_s": lat_per_art,
        "est_api_usd_per_1k_current": usd_promo,
        "est_api_usd_per_1k_post_cliff": usd_2027,
        "batches": batch_reports,
    }
    return summary, records_by_aid


def render_markdown_report(report: dict[str, Any]) -> str:
    """Format benchmark summary JSON into a compact Markdown decision report.

    Args:
        report: Combined benchmark report dictionary.

    Returns:
        Markdown document string ending with a newline.
    """
    lines = [
        "# Spike 0 — Next-Generation Gemini Model Benchmark Report",
        "",
        f"- **Generated (UTC):** {report['created_at']}",
        f"- **Sample size:** {report['sample_size']} articles across {len(report['source_spread'])} domains",
        f"- **Baseline arm:** `{report['baseline_arm']}`",
        "",
        "## Arm Comparison",
        "",
        "| Arm | Batches OK | Valid | Missing | Domain Err | Tok/Valid | Think % Out | Lat/Art (s) | Est USD/1k (Now) | Est USD/1k (2027) | Gate |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for arm in report["arms"]:
        gate = arm.get("gate") or {}
        verdict = gate.get("verdict") or ("BASELINE" if arm["arm"] == report["baseline_arm"] else "-")
        usd_now = f"${arm['est_api_usd_per_1k_current']:.2f}" if arm["est_api_usd_per_1k_current"] is not None else "n/a"
        usd_27 = f"${arm['est_api_usd_per_1k_post_cliff']:.2f}" if arm["est_api_usd_per_1k_post_cliff"] is not None else "n/a"
        lines.append(
            f"| `{arm['arm']}` | {arm['batches_ok']}/{arm['batches_total']} | "
            f"{arm['items_valid']}/{arm['items_total']} ({arm['valid_rate']*100:.1f}%) | "
            f"{arm['missing_ids']} | {arm['domain_errors']} | {arm['tokens_per_valid']:.0f} | "
            f"{arm['thinking_share_of_output']*100:.1f}% | {arm['latency_per_article_s']:.2f} | "
            f"{usd_now} | {usd_27} | **{verdict}** |"
        )

    lines.extend(["", "## Inter-Arm Agreement vs Baseline", ""])
    lines.append("| Arm | Shared | sn Agree | ts Agree | ek Agree | TIC F1 | Avg Entities | Median im Chars |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for arm in report["arms"]:
        ag = arm.get("agreement_vs_baseline") or {}
        ek_s = f"{ag['agree_ek']*100:.1f}%" if ag.get("agree_ek") is not None else "n/a"
        lines.append(
            f"| `{arm['arm']}` | {ag.get('shared', 0)} | {ag.get('agree_sn', 0)*100:.1f}% | "
            f"{ag.get('agree_ts', 0)*100:.1f}% | {ek_s} | {ag.get('tic_f1', 0):.3f} | "
            f"{ag.get('avg_entities', 0):.2f} | {ag.get('median_im_chars', 0)} |"
        )
    lines.append("")
    return "\n".join(lines)


def cmd_inspect(args: argparse.Namespace) -> int:
    """Print active model policy, role resolutions, warnings and available `agy` models.

    Args:
        args: Parsed CLI arguments.

    Returns:
        Exit code 0.
    """
    policy = load_model_policy()
    prof = active_profile(policy, explicit_profile=args.profile)
    roles = sorted(((policy.get("profiles") or {}).get(prof, {}).get("roles") or {}).keys())
    available = set(list_agy_models()) if args.check_agy else set()

    print(f"Active profile: {prof}")
    for role in roles:
        r0 = resolve_model(role, profile=prof, policy=policy)
        r2 = resolve_model(role, repair_round=2, profile=prof, policy=policy)
        esc = f" -> repair2={r2.model}" if r2.model != r0.model else ""
        avail_tag = ""
        if args.check_agy:
            avail_tag = " [agy:OK]" if r0.model in available else " [agy:MISSING]"
        warn_tag = f" warnings={list(r0.warnings)}" if r0.warnings else ""
        print(f"  {role:26s} model={r0.model}{esc} batch={r0.batch_size}{avail_tag}{warn_tag}")

    p_model = resolve_model("article_processor_v2", profile=prof, policy=policy).model
    v_model = resolve_model("adversarial_verifier", profile=prof, policy=policy).model
    cf = verify_cross_family(p_model, v_model, policy)
    print(f"Cross-family QA check ({p_model} vs {v_model}): ok={cf.ok} — {cf.note}")
    return 0


def cmd_preflight(args: argparse.Namespace) -> int:
    """Verify live breaker health, prefix presence and output directory isolation.

    Args:
        args: Parsed CLI arguments.

    Returns:
        Exit code 0 when all checks pass, 1 otherwise.
    """
    ok = True
    out_dir = Path(args.out)
    try:
        safe = assert_safe_output_dir(out_dir)
        print(f"OK   output_dir: {safe}")
    except ValueError as exc:
        print(f"FAIL output_dir: {exc}")
        ok = False

    if CORE_PATH.exists():
        print(f"OK   prefix: {CORE_PATH}")
    else:
        print(f"FAIL prefix missing: {CORE_PATH}")
        ok = False

    ops_db = Path(args.ops_db)
    ok_br, detail_br = check_live_breaker(ops_db)
    print(f"{'OK  ' if ok_br else 'FAIL'} live_breaker: {detail_br}")
    ok = ok and ok_br

    mdb = Path(args.monocle_db)
    if mdb.exists():
        print(f"OK   monocle_db (read-only): {mdb}")
    else:
        print(f"FAIL monocle_db missing: {mdb}")
        ok = False
    return 0 if ok else 1


def cmd_bench(args: argparse.Namespace) -> int:
    """Run an isolated multi-arm A/B benchmark and emit JSON and Markdown artifacts.

    Args:
        args: Parsed CLI arguments.

    Returns:
        Exit code 0 when all arms complete without aborts, 1 otherwise.
    """
    policy = load_model_policy()
    out_dir = assert_safe_output_dir(Path(args.out))
    out_dir.mkdir(parents=True, exist_ok=True)
    ops_db = Path(args.ops_db) if args.ops_db else None

    if ops_db is not None:
        ok_br, detail_br = check_live_breaker(ops_db)
        if not ok_br:
            print(f"ABORT: {detail_br}")
            return 1

    arms = [parse_arm_spec(s) for s in (args.arm or list(DEFAULT_ARMS))]
    for model, _b in arms:
        validate_model_for_role(model, "article_processor_v2", policy)

    sample = load_stratified_sample(
        Path(args.monocle_db),
        limit=args.limit,
        lookback_days=args.lookback_days,
    )
    if not sample:
        print("FAIL: no eligible non-thin articles found for benchmark sample.")
        return 1

    spread = Counter(a["domain"] for a in sample)
    (out_dir / "sample_articles.json").write_text(
        json.dumps(sample, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    arm_summaries: list[dict[str, Any]] = []
    arm_records_map: dict[str, dict[str, dict[str, Any]]] = {}
    any_aborted = False

    for model, batch_size in arms:
        print(f"Running arm {model}:{batch_size} on {len(sample)} articles...")
        summary, recs = run_arm(
            model,
            batch_size,
            sample,
            out_dir,
            ops_db=ops_db,
            timeout_seconds=args.timeout,
            policy=policy,
        )
        if summary["aborted_reason"]:
            any_aborted = True
            print(f"  ABORTED: {summary['aborted_reason']}")
        else:
            print(
                f"  DONE: {summary['batches_ok']}/{summary['batches_total']} OK, "
                f"{summary['items_valid']}/{summary['items_total']} valid "
                f"({summary['valid_rate']*100:.1f}%), "
                f"{summary['tokens_per_valid']:.0f} tok/valid, "
                f"think={summary['thinking_share_of_output']*100:.1f}%, "
                f"lat={summary['latency_per_article_s']:.2f}s/art"
            )
        arm_summaries.append(summary)
        arm_records_map[summary["arm"]] = recs

    baseline_arm = arm_summaries[0]["arm"]
    baseline_summary = arm_summaries[0]
    baseline_recs = arm_records_map[baseline_arm]

    for summary in arm_summaries:
        summary["agreement_vs_baseline"] = compute_inter_arm_agreement(
            arm_records_map[summary["arm"]],
            baseline_recs,
        )
        if summary["arm"] != baseline_arm:
            dec = evaluate_promotion_gate(summary, baseline_summary, policy=policy)
            summary["gate"] = {
                "verdict": dec.verdict,
                "passed_checks": list(dec.passed_checks),
                "failed_checks": list(dec.failed_checks),
                "warnings": list(dec.warnings),
            }

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "sample_size": len(sample),
        "source_spread": dict(spread.most_common()),
        "baseline_arm": baseline_arm,
        "arms": arm_summaries,
    }
    (out_dir / "bench_summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md = render_markdown_report(report)
    (out_dir / "bench_report.md").write_text(md, encoding="utf-8")
    print(f"Wrote report: {out_dir / 'bench_report.md'}")
    return 1 if any_aborted else 0


def cmd_gate(args: argparse.Namespace) -> int:
    """Evaluate a saved `bench_summary.json` against the promotion gate rules.

    Args:
        args: Parsed CLI arguments.

    Returns:
        Exit code 0 on PROMOTE, 2 on HOLD, 1 on REJECT.
    """
    policy = load_model_policy()
    report = json.loads(Path(args.summary).read_text(encoding="utf-8"))
    arms = {a["arm"]: a for a in report.get("arms") or []}
    base_key = args.baseline or report.get("baseline_arm")
    if base_key not in arms:
        print(f"FAIL: baseline arm {base_key!r} not found in {args.summary}")
        return 1
    if args.candidate not in arms:
        print(f"FAIL: candidate arm {args.candidate!r} not found in {args.summary}")
        return 1

    conformance = None
    if args.conformance:
        conformance = json.loads(Path(args.conformance).read_text(encoding="utf-8"))

    dec = evaluate_promotion_gate(arms[args.candidate], arms[base_key], conformance=conformance, policy=policy)
    print(json.dumps(
        {
            "baseline": base_key,
            "candidate": args.candidate,
            "verdict": dec.verdict,
            "passed_checks": list(dec.passed_checks),
            "failed_checks": list(dec.failed_checks),
            "warnings": list(dec.warnings),
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0 if dec.verdict == "PROMOTE" else (2 if dec.verdict == "HOLD" else 1)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for next-generation model benchmarking.

    Returns:
        Configured ArgumentParser instance.
    """
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="Show resolved models, warnings and cross-family checks")
    p_ins.add_argument("--profile", choices=["legacy", "canary", "nextgen"], default=None)
    p_ins.add_argument("--check-agy", action="store_true", help="Verify model IDs against local `agy models`")

    default_out = str(Path(tempfile.gettempdir()) / "news-scape-model-bench")
    default_ops = str(paths.data_root() / "ops.db")
    default_mdb = str(paths.data_root() / "monocle.db")

    p_pre = sub.add_parser("preflight", help="Check live breaker, prefix and output path safety")
    p_pre.add_argument("--out", default=default_out)
    p_pre.add_argument("--ops-db", default=default_ops)
    p_pre.add_argument("--monocle-db", default=default_mdb)

    p_ben = sub.add_parser("bench", help="Run isolated multi-arm A/B benchmark on stratified articles")
    p_ben.add_argument("--arm", action="append", help="Arm '<model>:<batch_size>' (repeatable)")
    p_ben.add_argument("--limit", type=int, default=50, help="Stratified article sample size")
    p_ben.add_argument("--lookback-days", type=int, default=14)
    p_ben.add_argument("--timeout", type=int, default=360)
    p_ben.add_argument("--out", default=default_out)
    p_ben.add_argument("--ops-db", default=default_ops)
    p_ben.add_argument("--monocle-db", default=default_mdb)

    p_gate = sub.add_parser("gate", help="Evaluate promotion gate on bench_summary.json")
    p_gate.add_argument("--summary", required=True, help="Path to bench_summary.json")
    p_gate.add_argument("--candidate", required=True, help="Candidate arm key '<model>:<batch>'")
    p_gate.add_argument("--baseline", default=None, help="Baseline arm key (defaults to summary baseline)")
    p_gate.add_argument("--conformance", default=None, help="Optional ADR-0017 gold-set JSON file")

    return ap


def main(argv: list[str] | None = None) -> int:
    """Run the model benchmark CLI.

    Args:
        argv: Command-line arguments; defaults to `sys.argv[1:]`.

    Returns:
        Process exit code.
    """
    args = build_parser().parse_args(argv)
    if args.cmd == "inspect":
        return cmd_inspect(args)
    if args.cmd == "preflight":
        return cmd_preflight(args)
    if args.cmd == "bench":
        return cmd_bench(args)
    if args.cmd == "gate":
        return cmd_gate(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
