"""Pure standard-library ThreadingHTTPServer JSON API for print_quote_ab."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from typing import Any
from urllib.parse import parse_qs, urlparse

from print_quote_ab.ab_pipeline import PrintQuoteAbPipeline
from print_quote_ab.press_ab_probe import PressProbeInput
from print_quote_ab.print_exp_registry import InvalidPolicyError, RollbackCommand, StaleRevisionError


ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness and active policy digest probe"},
    {"method": "GET", "path": "/routes", "summary": "List registered HTTP API endpoints"},
    {"method": "GET", "path": "/api/registry/active", "summary": "Inspect active experiment revision"},
    {"method": "POST", "path": "/api/registry/publish", "summary": "Optimistic-lock policy rollout"},
    {"method": "POST", "path": "/api/registry/rollback", "summary": "Atomic rollback to fallback strategy"},
    {"method": "POST", "path": "/api/router/bucket", "summary": "Normalize order and assign layer buckets"},
    {"method": "POST", "path": "/api/matrix/arbitrate", "summary": "Arbitrate overlapping orthogonal rules"},
    {"method": "POST", "path": "/api/srm/check", "summary": "Run Pearson chi-square SRM and Welford check"},
    {"method": "POST", "path": "/api/breaker/evaluate", "summary": "Evaluate color/waste circuit breaker"},
    {"method": "POST", "path": "/api/uplift/evaluate", "summary": "Evaluate shifted LogSumExp margin uplift"},
    {"method": "POST", "path": "/api/oos/probe", "summary": "Run Helmholtz free-energy OOD guard"},
    {"method": "GET", "path": "/api/ledger/entries", "summary": "Read hash-chained verdict and breaker entries"},
    {"method": "POST", "path": "/api/ledger/export", "summary": "Atomically export ledger JSON snapshot"},
    {"method": "POST", "path": "/api/pipeline/decide", "summary": "Full pipeline order routing and verdict"},
    {"method": "POST", "path": "/api/quote/decide", "summary": "Targeted quote with spec-cluster group and voucher"},
)


class _PrintQuoteRequestHandler(BaseHTTPRequestHandler):
    """JSON request dispatcher backed by a shared PrintQuoteAbPipeline instance."""

    pipeline: PrintQuoteAbPipeline

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/healthz":
            rev = self.pipeline.registry.get_active_revision()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "print_quote_ab",
                    "active_version": rev.version if rev else 0,
                    "config_hash": rev.config_hash if rev else "",
                },
            )
            return

        if path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_CATALOG)})
            return

        if path == "/api/registry/active":
            rev = self.pipeline.registry.get_active_revision()
            self._send_json(
                HTTPStatus.OK,
                {
                    "revision": rev.to_dict() if rev else None,
                    "events": self.pipeline.store.list_events(limit=20),
                },
            )
            return

        if path == "/api/ledger/entries":
            limit = int(query.get("limit", ["100"])[0])
            entries = self.pipeline.ledger.list_entries(limit=limit)
            chain = self.pipeline.ledger.verify_chain()
            self._send_json(
                HTTPStatus.OK,
                {
                    "entries": [e.to_dict() for e in entries],
                    "chain": chain.to_dict(),
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "route not found", "path": path})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        try:
            if path == "/api/router/bucket":
                allocs = self.pipeline.router.route_order(body, self.pipeline.active_layers())
                self._send_json(HTTPStatus.OK, {"allocations": [a.to_dict() for a in allocs]})
                return

            if path == "/api/matrix/arbitrate":
                rules = body.get("rules") or self.pipeline.active_rules()
                buckets = {str(k): int(v) for k, v in (body.get("layer_buckets") or {}).items()}
                dec = self.pipeline.matrix.arbitrate(
                    rules=rules,
                    layer_buckets=buckets,
                    eval_timestamp=body["eval_timestamp"],
                    paper_gsm=int(body.get("paper_gsm", 157)),
                    color_mode=str(body.get("color_mode", "CMYK_4_0")),
                )
                self._send_json(HTTPStatus.OK, dec.to_dict())
                return

            if path == "/api/srm/check":
                srm = self.pipeline.watchdog.check_srm(
                    observed_counts={str(k): int(v) for k, v in body["observed_counts"].items()},
                    expected_ratios={str(k): float(v) for k, v in body["expected_ratios"].items()},
                    alpha=float(body.get("alpha", 0.001)),
                )
                welford = None
                if "delta_e_series" in body:
                    welford = self.pipeline.watchdog.monitor_delta_e_series(
                        [float(x) for x in body["delta_e_series"]],
                        baseline_mean=float(body.get("baseline_mean", 1.6)),
                    ).to_dict()
                self._send_json(HTTPStatus.OK, {"srm": srm.to_dict(), "welford": welford})
                return

            if path == "/api/breaker/evaluate":
                res = self.pipeline.inspect_guardrails(
                    observed_counts=body.get("observed_counts", {"control": 100, "treatment": 100}),
                    expected_ratios=body.get("expected_ratios", {"control": 0.5, "treatment": 0.5}),
                    delta_e_series=body.get("delta_e_series", [1.6, 1.7]),
                    telemetry_snapshot=body["telemetry_snapshot"],
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/uplift/evaluate":
                report = self.pipeline.uplift.evaluate_uplift(
                    control=body["control"],
                    treatment=body["treatment"],
                    model_logits=body.get("model_logits"),
                    alpha=float(body.get("alpha", 0.05)),
                )
                self._send_json(HTTPStatus.OK, report.to_dict())
                return

            if path == "/api/oos/probe":
                norm = self.pipeline.router.normalize_order(body)
                probe_in = PressProbeInput(
                    press_order_id=norm.press_order_id,
                    shop_tenant_id=norm.shop_tenant_id,
                    substrate_type=norm.substrate_type,
                    color_mode=norm.color_mode,
                    sheet_format=norm.sheet_format,
                    paper_gsm=norm.paper_gsm,
                    run_copies=norm.run_copies,
                    quote_logits=tuple(float(x) for x in body.get("quote_logits", [])),
                    contamination_tag=str(body.get("contamination_tag", "")),
                )
                res = self.pipeline.probe.evaluate_probe(probe_in)
                self._send_json(HTTPStatus.OK, res.to_dict())
                return

            if path == "/api/registry/publish":
                res = self.pipeline.publish_policy(
                    expected_version=int(body["expected_version"]),
                    policy_payload=body["policy_payload"],
                    operator=str(body.get("operator", "api_operator")),
                    note=str(body.get("note", "api publish")),
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/registry/rollback":
                rev, broadcast = self.pipeline.registry.trigger_rollback(
                    RollbackCommand(
                        expected_version=int(body["expected_version"]),
                        reason_code=str(body.get("reason_code", "MANUAL_ROLLBACK")),
                        experiment_id=str(body.get("experiment_id", "EXP_MANUAL")),
                        layer_id=str(body.get("layer_id", "L_IMPOSE_PACK")),
                        fallback_strategy=str(body.get("fallback_strategy", "BASELINE_SAFE_IMPOSITION")),
                        operator=str(body.get("operator", "api_operator")),
                    )
                )
                self._send_json(
                    HTTPStatus.OK,
                    {"revision": rev.to_dict(), "broadcast": broadcast.to_dict()},
                )
                return

            if path == "/api/ledger/export":
                receipt = self.pipeline.export_ledger_snapshot(body.get("target_path"))
                self._send_json(HTTPStatus.OK, receipt)
                return

            if path == "/api/pipeline/decide":
                decision = self.pipeline.route_and_decide(
                    raw_order=body.get("order", body),
                    eval_timestamp=body.get("eval_timestamp"),
                )
                self._send_json(HTTPStatus.OK, decision)
                return

            if path == "/api/quote/decide":
                receipt = self.pipeline.quote_and_decide(
                    raw_order=body.get("order", body),
                    order_kind=body.get("order_kind"),
                    eval_timestamp=body.get("eval_timestamp"),
                )
                self._send_json(HTTPStatus.OK, receipt)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "route not found", "path": path})
        except StaleRevisionError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": str(exc),
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                },
            )
        except (InvalidPolicyError, KeyError, ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})


def create_http_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    pipeline: PrintQuoteAbPipeline | None = None,
) -> ThreadingHTTPServer:
    """Create configured ThreadingHTTPServer bound to host and port."""
    app_pipeline = pipeline or PrintQuoteAbPipeline()

    class _BoundHandler(_PrintQuoteRequestHandler):
        pipeline = app_pipeline

    return ThreadingHTTPServer((host, port), _BoundHandler)
