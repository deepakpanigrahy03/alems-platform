#!/usr/bin/env python3
"""
scripts/serving/otlp_receiver.py: minimal OTLP/HTTP trace receiver for A-LEMS (SPEC 46.17).

Runs with the vLLM venv python (it ships opentelemetry-proto; the A-LEMS venv does not):
    /opt/ai-stack/envs/vllm-env/bin/python3 scripts/serving/otlp_receiver.py \
        --port 4318 --spool ~/.alems/engine_spool

vLLM must export with OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf and
--otlp-traces-endpoint http://127.0.0.1:4318/v1/traces.
Each span that carries gen_ai.request.id is appended as one JSON line to
<spool>/spans_YYYYMMDD.jsonl: {trace_id, span_id, name, start_ns, end_ns, attrs}.
The receiver never touches the A-LEMS store; core/llm/engine_timing.fill_run reads the spool.
"""

import argparse
import gzip
import json
import logging
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

logger = logging.getLogger("otlp_receiver")
SPOOL = os.path.expanduser("~/.alems/engine_spool")


def _value(v):
    """Unwrap an OTLP AnyValue into a plain python value."""
    kind = v.WhichOneof("value")
    return getattr(v, kind) if kind else None


def _spans(req):
    """Yield flat span dicts from an ExportTraceServiceRequest."""
    for rs in req.resource_spans:
        for ss in rs.scope_spans:
            for sp in ss.spans:
                attrs = {kv.key: _value(kv.value) for kv in sp.attributes}
                # only request spans are useful for the join; skip the rest
                if "gen_ai.request.id" not in attrs:
                    continue
                yield {"trace_id": sp.trace_id.hex(), "span_id": sp.span_id.hex(), "name": sp.name,
                       "start_ns": int(sp.start_time_unix_nano), "end_ns": int(sp.end_time_unix_nano),
                       "attrs": attrs}


class Handler(BaseHTTPRequestHandler):
    """Accept POST /v1/traces with protobuf bodies; append spans to the spool."""

    def do_POST(self):  # noqa: N802 (http.server naming)
        if self.path.rstrip("/") != "/v1/traces":
            self.send_response(404); self.end_headers(); return
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.headers.get("Content-Encoding", "") == "gzip":
            body = gzip.decompress(body)
        n = 0
        try:
            req = ExportTraceServiceRequest()
            req.ParseFromString(body)
            path = os.path.join(SPOOL, "spans_%s.jsonl" % time.strftime("%Y%m%d"))
            with open(path, "a") as fh:
                for s in _spans(req):
                    fh.write(json.dumps(s, default=str) + "\n"); n += 1
        except Exception as exc:
            # a bad batch is logged and acknowledged so the exporter does not retry forever
            logger.warning("bad OTLP batch: %s", exc)
        out = ExportTraceServiceResponse().SerializeToString()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers(); self.wfile.write(out)
        logger.debug("stored %d spans", n)

    def log_message(self, fmt, *args):
        """Silence per request access logs."""
        return


def main():
    """Parse args and serve until killed."""
    global SPOOL
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=4318)
    ap.add_argument("--spool", default=SPOOL)
    a = ap.parse_args()
    SPOOL = os.path.expanduser(a.spool)
    os.makedirs(SPOOL, exist_ok=True)
    logging.basicConfig(level=logging.INFO)
    logger.info("OTLP receiver on %s:%d, spool %s", a.host, a.port, SPOOL)
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
