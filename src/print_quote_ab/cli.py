"""Command-line interface for print_quote_ab routing, guardrails, uplift, and API server."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Sequence

from print_quote_ab.ab_pipeline import PrintQuoteAbPipeline
from print_quote_ab.press_ab_probe import PressProbeInput
from print_quote_ab.rest_server import create_http_server


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="print_quote_ab",
        description="On-demand printing imposition A/B routing and color-complaint circuit breaker CLI",
    )
    parser.add_argument("--db-path", default=None, help="SQLite WAL ledger file path (defaults to env or :memory:)")
    sub = parser.add_subparsers(dest="command", required=True)

    serve_p = sub.add_parser("serve", help="Start pure stdlib HTTP JSON API server")
    serve_p.add_argument("--host", default=os.getenv("PRINT_AB_HOST", "0.0.0.0"))
    serve_p.add_argument("--port", type=int, default=int(os.getenv("PRINT_AB_PORT", "8000")))

    sub.add_parser("demo", help="Run clean end-to-end sample demonstration")
    sub.add_parser("degraded", help="Run dirty-data and circuit-breaker rollback demonstration")

    route_p = sub.add_parser("route", help="Normalize one order and assign orthogonal buckets")
    route_p.add_argument("--order-id", required=True)
    route_p.add_argument("--tenant-id", default="SH_PRINT_01")
    route_p.add_argument("--paper-gsm", required=True)
    route_p.add_argument("--color-spec", required=True)
    route_p.add_argument("--run-copies", required=True)
    route_p.add_argument("--sheet-format", default="A4")
    route_p.add_argument("--substrate", default="铜版纸")
    route_p.add_argument("--eval-timestamp", default=None)

    quote_p = sub.add_parser("quote", help="Targeted quote with spec-cluster group and voucher booking")
    quote_p.add_argument("--order-id", required=True)
    quote_p.add_argument("--tenant-id", default="SH_PRINT_01")
    quote_p.add_argument("--paper-gsm", required=True)
    quote_p.add_argument("--color-spec", required=True)
    quote_p.add_argument("--run-copies", required=True)
    quote_p.add_argument("--sheet-format", default="A4")
    quote_p.add_argument("--substrate", default="铜版纸")
    quote_p.add_argument("--probe", action="store_true", help="Simulate quote without consuming a formal voucher")
    quote_p.add_argument("--eval-timestamp", default=None)

    srm_p = sub.add_parser("srm", help="Run Pearson chi-square SRM and Welford check from JSON file")
    srm_p.add_argument("--input", required=True)
    srm_p.add_argument("--dirty", action="store_true", help="Evaluate skewed dirty branch inside sample JSON")

    uplift_p = sub.add_parser("uplift", help="Run shifted LogSumExp margin uplift evaluation from JSON file")
    uplift_p.add_argument("--input", required=True)
    uplift_p.add_argument("--case", default="normal_uplift", choices=["normal_uplift", "empty_bucket_case", "zero_conversion_case"])

    pub_p = sub.add_parser("publish", help="Publish a new policy revision with optimistic version lock")
    pub_p.add_argument("--expected-version", type=int, required=True)
    pub_p.add_argument("--policy-id", default="print_impose_ab_v2")
    pub_p.add_argument("--note", default="cli rollout")

    oos_p = sub.add_parser("eval-oos", help="Evaluate Helmholtz free-energy OOD probe on sample orders JSON")
    oos_p.add_argument("--input", required=True)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning exit code."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    pipeline = PrintQuoteAbPipeline(db_path=args.db_path)

    if args.command == "serve":
        server = create_http_server(host=args.host, port=args.port, pipeline=pipeline)
        print(f"print_quote_ab HTTP API listening on http://{args.host}:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if args.command == "demo":
        result = pipeline.run_demo()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        result = pipeline.run_degraded_demo()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "route":
        order = {
            "press_order_id": args.order_id,
            "shop_tenant_id": args.tenant_id,
            "paper_gsm": args.paper_gsm,
            "color_spec": args.color_spec,
            "run_copies": args.run_copies,
            "sheet_format": args.sheet_format,
            "substrate_type": args.substrate,
        }
        result = pipeline.route_and_decide(order, eval_timestamp=args.eval_timestamp)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "quote":
        order = {
            "press_order_id": args.order_id,
            "shop_tenant_id": args.tenant_id,
            "paper_gsm": args.paper_gsm,
            "color_spec": args.color_spec,
            "run_copies": args.run_copies,
            "sheet_format": args.sheet_format,
            "substrate_type": args.substrate,
        }
        result = pipeline.quote_and_decide(
            order,
            order_kind="PROBE" if args.probe else "FORMAL",
            eval_timestamp=args.eval_timestamp,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "srm":
        doc = json.loads(Path(args.input).read_text(encoding="utf-8"))
        branch = doc["srm_skewed_dirty"] if args.dirty else doc["srm_healthy"]
        srm = pipeline.watchdog.check_srm(branch["observed_counts"], branch["expected_ratios"], branch.get("alpha", 0.001))
        welford = pipeline.watchdog.monitor_delta_e_series(doc.get("delta_e_large_offset_series", []))
        print(json.dumps({"srm": srm.to_dict(), "welford": welford.to_dict()}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "uplift":
        doc = json.loads(Path(args.input).read_text(encoding="utf-8"))
        case = doc[args.case]
        report = pipeline.uplift.evaluate_uplift(
            control=case["control"],
            treatment=case["treatment"],
            model_logits=doc.get("extreme_positive_logits"),
        )
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "publish":
        result = pipeline.publish_policy(
            expected_version=args.expected_version,
            policy_payload={"policy_id": args.policy_id, "fallback_strategy": "BASELINE_SAFE_IMPOSITION"},
            operator="cli_operator",
            note=args.note,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "eval-oos":
        doc = json.loads(Path(args.input).read_text(encoding="utf-8"))
        results = []
        for raw in doc.get("orders", []):
            norm = pipeline.router.normalize_order(raw)
            res = pipeline.probe.evaluate_probe(
                PressProbeInput(
                    press_order_id=norm.press_order_id,
                    shop_tenant_id=norm.shop_tenant_id,
                    substrate_type=norm.substrate_type,
                    color_mode=norm.color_mode,
                    sheet_format=norm.sheet_format,
                    paper_gsm=norm.paper_gsm,
                    run_copies=norm.run_copies,
                    quote_logits=tuple(float(x) for x in raw.get("quote_logits", [])),
                    contamination_tag=str(raw.get("contamination_tag", "")),
                )
            )
            results.append(res.to_dict())
        print(json.dumps({"probe_results": results}, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
