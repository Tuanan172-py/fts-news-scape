"""Export a stratified 30-article CON-1 golden-set worksheet for human provider conformance labelling."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.staging import safe_json_dump  # noqa: E402
from src.core.stdio import force_utf8_stdio  # noqa: E402

force_utf8_stdio()


def build_con1_template(records: list[dict[str, Any]], *, limit: int = 30) -> list[dict[str, Any]]:
    """Select a stratified sample across sources and time-sensitivity buckets without fabricating labels.

    Leaves `human_sentiment`, `human_time_sensitivity`, and `human_tickers` set to `None` so the
    human reviewer explicitly confirms every ground-truth label for `provider_conformance.py`.

    Args:
        records: Candidate article dicts containing `article_id`, `title`, `source_domain`, and `summary`.
        limit: Target sample size, defaulting to 30 articles per ADR-0017.

    Returns:
        List of review worksheet entries ready for human annotation.
    """
    buckets: dict[str, list[dict[str, Any]]] = {}
    for rec in sorted(records, key=lambda r: (str(r.get("published_at") or ""), str(r.get("article_id") or ""))):
        aid = str(rec.get("article_id") or "").strip()
        title = str(rec.get("title") or "").strip()
        if not aid or not title:
            continue
        key = f"{rec.get('source_domain') or 'unknown'}|{rec.get('time_sensitivity') or 'today'}"
        buckets.setdefault(key, []).append(rec)

    ordered_keys = sorted(buckets)
    picked: list[dict[str, Any]] = []
    idx = 0
    while len(picked) < limit and ordered_keys:
        progressed = False
        for k in ordered_keys:
            if idx < len(buckets[k]):
                r = buckets[k][idx]
                picked.append({
                    "article_id": r["article_id"],
                    "source_domain": r.get("source_domain") or "",
                    "published_at": r.get("published_at") or "",
                    "title": r.get("title") or "",
                    "model_summary_ref": r.get("summary") or "",
                    "model_sentiment_ref": r.get("sentiment") or "",
                    "model_time_sensitivity_ref": r.get("time_sensitivity") or "",
                    "model_entities_ref": list(r.get("entities") or []),
                    "human_sentiment": None,
                    "human_time_sensitivity": None,
                    "human_tickers": None,
                    "reviewer_notes": "",
                })
                progressed = True
                if len(picked) >= limit:
                    break
        if not progressed:
            break
        idx += 1
    return picked


def load_from_parquet(parquet_root: Path, *, max_partitions: int = 10) -> list[dict[str, Any]]:
    """Read recent enriched articles from a read-only Lakehouse Parquet root.

    Args:
        parquet_root: Root directory containing `parquet/articles/` partitions.
        max_partitions: Number of most recent partition files to sample from.

    Returns:
        List of article dictionaries.
    """
    import pyarrow.parquet as pq

    files = sorted((parquet_root / "parquet" / "articles").rglob("part-*.parquet"))[-max_partitions:]
    rows: list[dict[str, Any]] = []
    cols = ["article_id", "source_domain", "published_at", "title", "summary",
            "sentiment", "time_sensitivity", "entities"]
    for fp in files:
        tbl = pq.read_table(fp, columns=cols)
        for item in tbl.to_pylist():
            if (item.get("summary") or "").strip():
                rows.append(item)
    return rows


def main(argv: list[str] | None = None) -> int:
    """Run the CLI to generate a blank human-review CON-1 worksheet from Parquet or JSON input.

    Args:
        argv: Optional CLI argument vector.

    Returns:
        Exit code 0 on success, 1 when input is missing.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--parquet-root", help="Read-only Lakehouse directory containing parquet/articles.")
    parser.add_argument("--input-json", help="Alternative JSON list of candidate articles.")
    parser.add_argument("--out", required=True, help="Output JSON worksheet path.")
    parser.add_argument("--limit", type=int, default=30, help="Number of stratified articles to sample.")
    args = parser.parse_args(argv)

    records: list[dict[str, Any]] = []
    if args.input_json:
        records = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
    elif args.parquet_root:
        records = load_from_parquet(Path(args.parquet_root))
    else:
        print("Specify --parquet-root or --input-json.", file=sys.stderr)
        return 1

    sheet = build_con1_template(records, limit=max(1, args.limit))
    safe_json_dump({"schema": "con1-human-review/1", "count": len(sheet), "items": sheet}, Path(args.out))
    print(json.dumps({"written": str(args.out), "count": len(sheet)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
