"""Turn article-compact-v3 outputs into impact labels keyed by catalog id (draft ADR-0028).

Usage: python scripts/impact_labels.py DIR --out labels.jsonl

DIR holds, per batch NAME, ``NAME.task.json`` (the packet), ``NAME.map.json`` (``{"index": {"<i>": article_id}}``,
the satellite's map format) and ``NAME.output.json`` (the model's raw answer).

Each label line: ``{article_id, summary_match, entities, impacts: [{entity, dir, sev, horizon, channel, why, surface}]}``,
the shape the monorepo's gold-set tooling reads. Rules:
    A record that fails ``validate_record(..., impacts=True)`` is reported and yields no label line.
    An ``x`` item whose surface the resolver cannot place in the catalog is counted ``unresolved`` and dropped.
    Two surfaces resolving to one id keep the higher severity and count a ``collision``.
    ``summary_match`` is always ``match``: the model is not asked to judge it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.agent.article_contract import salvage_records, unwrap_tool_envelope, validate_record  # noqa: E402
from src.core.stdio import force_utf8_stdio  # noqa: E402


def to_labels(batches: list[tuple[dict, dict, str]], resolver) -> tuple[list[dict], dict]:
    """Validate and resolve batches of ``(packet, map, raw output)``.

    Args:
        batches: One tuple per batch.
        resolver: Object with ``resolve_one(surface, group, title=...)`` returning ``entity_id`` or None.

    Returns:
        ``(labels, stats)``; stats count articles, labelled, rejected (with error codes), missing,
        x items, unresolved and collisions.
    """
    labels: list[dict] = []
    st = Counter()
    errors: Counter = Counter()
    for packet, mapping, raw in batches:
        index = mapping.get("index") or {}
        articles = {str(a["i"]): a for a in packet.get("a") or []}
        records, broken = salvage_records(unwrap_tool_envelope(raw))
        st["broken"] += broken
        by_i = {str(r.get("i")): r for r in records if isinstance(r, dict)}
        for i, article_id in index.items():
            st["articles"] += 1
            rec, art = by_i.get(str(i)), articles.get(str(i))
            if rec is None or art is None:
                st["missing"] += 1
                continue
            out, errs = validate_record(rec, art["p"], title=art.get("t", ""), impacts=True)
            if errs:
                st["rejected"] += 1
                errors.update(errs)
                continue
            impacts: dict[str, dict] = {}
            for item in out["x"]:
                st["x_items"] += 1
                eid = resolver.resolve_one(item["surface"], item["group"], title=art.get("t", "")).entity_id
                if not eid:
                    st["unresolved"] += 1
                    continue
                row = {"entity": eid, **{k: item[k] for k in ("dir", "sev", "horizon", "channel", "why", "surface")}}
                if eid in impacts:
                    st["collisions"] += 1
                    if row["sev"] <= impacts[eid]["sev"]:
                        continue
                impacts[eid] = row
            st["labelled"] += 1
            labels.append({"article_id": article_id, "summary_match": "match", "entities": sorted(impacts),
                           "impacts": [impacts[k] for k in sorted(impacts)],
                           "_row": {"title": art.get("t", ""), "published_at": packet.get("d"), "summary": out["s"],
                                    "time_sensitivity": "urgent" if out["ts"] == "urg" else out["ts"]}})
    keys = ("articles", "labelled", "rejected", "missing", "broken", "x_items", "unresolved", "collisions")
    stats = {**{k: st[k] for k in keys},
             "error_codes": dict(errors)}
    return labels, stats


def engine_row(label: dict, runner: str, model: str) -> dict:
    """One knowledge-engine news row (``okf_core.knowledge.news.ingest`` input) from a label line."""
    return {"article_id": label["article_id"], **label["_row"], "runner": runner, "model": model,
            "impacts": [{"id": i["entity"], **{k: i[k] for k in ("surface", "dir", "sev", "horizon", "channel", "why")}}
                        for i in label["impacts"]]}


def main(argv=None) -> int:
    force_utf8_stdio()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dir", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--rows", type=Path, help="also write knowledge-engine news rows (needs --runner, --model)")
    ap.add_argument("--runner")
    ap.add_argument("--model")
    args = ap.parse_args(argv)
    if args.rows and not (args.runner and args.model):
        ap.error("--rows needs --runner and --model")
    names = sorted(p.name[: -len(".output.json")] for p in args.dir.glob("*.output.json"))
    if not names:
        print(f"0 batches found in {args.dir} (no *.output.json)")
        return 2
    batches = []
    for n in names:
        batches.append((json.loads((args.dir / f"{n}.task.json").read_text(encoding="utf-8")),
                        json.loads((args.dir / f"{n}.map.json").read_text(encoding="utf-8")),
                        (args.dir / f"{n}.output.json").read_text(encoding="utf-8")))
    from src.agent.entities import load_registry
    from src.agent.intent_resolve import IntentResolver
    labels, stats = to_labels(batches, IntentResolver(load_registry()))
    args.out.write_text("".join(json.dumps({k: v for k, v in r.items() if k != "_row"}, ensure_ascii=False) + "\n"
                                for r in labels), encoding="utf-8")
    if args.rows:
        args.rows.write_text("".join(json.dumps(engine_row(r, args.runner, args.model), ensure_ascii=False) + "\n"
                                     for r in labels), encoding="utf-8")
    print(json.dumps({"batches": len(names), **stats}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
