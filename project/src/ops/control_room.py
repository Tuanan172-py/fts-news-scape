"""Máy chủ HTTP cục bộ của Phòng điều khiển: các đường JSON chỉ đọc và một trang tĩnh."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from src.ops import improve, present
from src.ops import supervision as sv
from src.ops.breakers import Breakers
from src.ops.config import OpsPaths, resolve_paths
from src.ops.store import OpsStore

WEB_DIR = Path(__file__).resolve().parent / "web"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}


def post_cdc_webhook(url: str, events: list[dict[str, Any]], *, timeout: float = 3.0) -> bool:
    """Đẩy lô sự kiện CDC tới endpoint webhook bên ngoài theo cơ chế best-effort.

    Args:
        url: Địa chỉ HTTP(S) nhận sự kiện JSON.
        events: Danh sách sự kiện CDC cần gửi.
        timeout: Thời gian chờ tối đa tính bằng giây.

    Returns:
        True khi máy chủ đích trả mã HTTP nhỏ hơn 400, False khi lỗi hoặc URL rỗng.
    """
    target = (url or "").strip()
    if not target or not events:
        return False
    body = json.dumps(
        {
            "events": events,
            "count": len(events),
            "next_seq": events[-1].get("seq_id"),
        },
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    req = urllib.request.Request(
        target,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200)) < 400
    except (urllib.error.URLError, OSError, ValueError):
        return False


class _Server(ThreadingHTTPServer):
    """Máy chủ không cho hai tiến trình dùng chung một cổng.

    Trên Windows `SO_REUSEADDR` cho phép bind trùng cổng đang nghe, khác với Linux; tắt nó
    thì tiến trình thứ hai nhận lỗi và Phòng điều khiển bỏ qua thay vì tranh cổng.
    """

    allow_reuse_address = False
    daemon_threads = True


class ControlRoom:
    """Phục vụ Phòng điều khiển trên `127.0.0.1`, đọc từ `ops.db`.

    Chỉ nhận yêu cầu có header Host là địa chỉ cục bộ (chống DNS rebinding). Thao tác
    ghi duy nhất là quyết định đề xuất cải tiến, và cần mã thông hành do trang tự nhúng.

    Attributes:
        store: Store vận hành.
        cfg: Cấu hình đầy đủ.
        paths: Đường dẫn vận hành.
        breakers: Breaker theo provider.
        port: Cổng đang nghe sau khi `start`.
        token: Mã thông hành của lần chạy này.
    """

    def __init__(self, store: OpsStore, cfg: dict, paths: OpsPaths, breakers: Breakers, *,
                 port: int | None = None, harness: Callable | None = None) -> None:
        """Dựng máy chủ, chưa lắng nghe.

        Args:
            store: Store vận hành.
            cfg: Cấu hình đầy đủ.
            paths: Đường dẫn vận hành.
            breakers: Breaker theo provider.
            port: Cổng; None lấy từ cấu hình, 0 để hệ điều hành chọn (kiểm thử).
            harness: Hàm gọi harness CLI, thay được trong kiểm thử.
        """
        self.store, self.cfg, self.paths, self.breakers = store, cfg, paths, breakers
        self.port = cfg["control_room"]["port"] if port is None else port
        self.token = secrets.token_urlsafe(24)
        self._harness = harness or improve._harness
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._webhook_thread: threading.Thread | None = None

    # ── điều khiển vòng đời ──────────────────────────────────────────────────
    def start(self) -> bool:
        """Mở cổng và chạy máy chủ ở luồng nền.

        Returns:
            False khi cổng đã bị chiếm; daemon vẫn chạy bình thường.
        """
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:  # không ghi log từng yêu cầu
                return

            def _host_ok(self) -> bool:
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
                return host in LOCAL_HOSTS

            def _send(self, code: int, body: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                           "application/json; charset=utf-8")

            def do_GET(self) -> None:  # noqa: N802
                if not self._host_ok():
                    return self._json(403, {"error": "host không hợp lệ"})
                parsed = urlparse(self.path)
                if parsed.path.rstrip("/") == "/api/v1/events/stream":
                    app._serve_sse(self, parsed)
                    return
                try:
                    code, payload, ctype = app.route_get(parsed)
                except Exception as exc:  # noqa: BLE001 — lỗi một đường không làm sập máy chủ
                    return self._json(500, {"error": str(exc)[:200]})
                if ctype == "json":
                    return self._json(code, payload)
                self._send(code, payload, ctype)

            def do_POST(self) -> None:  # noqa: N802
                if not self._host_ok():
                    return self._json(403, {"error": "host không hợp lệ"})
                if self.headers.get("X-CR-Token") != app.token:
                    return self._json(403, {"error": "thiếu mã thông hành"})
                try:
                    code, payload = app.route_post(urlparse(self.path))
                except Exception as exc:  # noqa: BLE001
                    return self._json(500, {"error": str(exc)[:200]})
                self._json(code, payload)

        self._stop_event.clear()
        try:
            self._server = _Server(("127.0.0.1", int(self.port)), Handler)
        except OSError as exc:
            self.store.emit("control_room.bind_failed", f"cổng {self.port}: {exc}", level="warn")
            return False
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="control-room",
            daemon=True,
        )
        self._thread.start()
        webhook_url = self._resolve_webhook_url()
        if webhook_url:
            self._webhook_thread = threading.Thread(
                target=self._webhook_loop,
                args=(webhook_url,),
                name="cdc-webhook",
                daemon=True,
            )
            self._webhook_thread.start()
        self.store.emit("control_room.started", f"Phòng điều khiển tại http://127.0.0.1:{self.port}")
        return True

    def stop(self) -> None:
        """Dừng máy chủ và đánh thức các luồng SSE hoặc webhook đang mở."""
        self._stop_event.set()
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._webhook_thread and self._webhook_thread.is_alive():
            self._webhook_thread.join(timeout=0.2)
            self._webhook_thread = None

    # ── định tuyến ───────────────────────────────────────────────────────────
    def route_get(self, url) -> tuple[int, object, str]:
        """Xử lý một yêu cầu GET.

        Args:
            url: Kết quả `urlparse` của đường dẫn.

        Returns:
            Bộ ba (mã HTTP, nội dung, kiểu); kiểu `json` nghĩa là nội dung là đối tượng.
        """
        path, q = url.path.rstrip("/") or "/", parse_qs(url.query)
        if path == "/":
            html = (WEB_DIR / "control_room.html").read_text(encoding="utf-8")
            return 200, html.replace("__CR_TOKEN__", self.token).encode("utf-8"), \
                "text/html; charset=utf-8"
        s, c, p, b = self.store, self.cfg, self.paths, self.breakers
        if path == "/api/labels":
            return 200, present.LABELS, "json"
        if path == "/api/attention":
            return 200, sv.state(s, c, p, b)["attention"], "json"
        if path == "/api/state":
            return 200, sv.state(s, c, p, b), "json"
        if path == "/api/map":
            return 200, sv.build_map(s, c, p, b), "json"
        if path == "/api/waves":
            return 200, sv.waves(s, int(q.get("limit", ["20"])[0])), "json"
        if path.startswith("/api/trace/"):
            return 200, sv.trace_of(s, path.rsplit("/", 1)[1]), "json"
        if path == "/api/agents":
            reg = sv.registry()
            return 200, [{"id": a, "class": v.get("class"), "status": v.get("status"),
                          "skill": sv.Path(str(v.get("skill") or "")).parent.name or None,
                          "model": v.get("model")} for a, v in reg.items()], "json"
        if path.startswith("/api/agent/"):
            card = sv.agent_card(s, path.rsplit("/", 1)[1])
            return (200, card, "json") if card else (404, {"error": "không có tác nhân"}, "json")
        if path == "/api/incidents":
            return 200, sv.incidents(s, b), "json"
        if path == "/api/kpi":
            return 200, {"series": sv.kpi_series(s, 14), "anomalies": sv.anomalies(s)}, "json"
        if path == "/api/improvements":
            return 200, sv.proposals(s), "json"
        if path == "/api/v1/events":
            return 200, self._delivery_events(q), "json"
        return 404, {"error": "không có đường dẫn này"}, "json"

    def _monocle_db_file(self) -> Path | None:
        """Xác định đường dẫn monocle.db phù hợp mà không rò rỉ DB sản xuất khi cô lập."""
        from src.core.config import resolve_db_path

        candidate = self.paths.data_dir / "monocle.db"
        isolated = self.paths.data_dir.resolve() != resolve_paths().data_dir.resolve()
        if isolated:
            return candidate if candidate.exists() else None
        db_file = candidate if candidate.exists() else resolve_db_path()
        return db_file if db_file.exists() else None

    @staticmethod
    def _parse_event_filters(q: dict[str, list[str]]) -> dict[str, Any]:
        """Phân tách tham số truy vấn lọc sự kiện CDC từ query string."""
        try:
            since_seq = int((q.get("since_seq") or ["0"])[0])
        except ValueError:
            since_seq = 0
        try:
            limit = max(1, min(int((q.get("limit") or ["500"])[0]), 1000))
        except ValueError:
            limit = 500
        ts = (q.get("ts") or q.get("time_sensitivity") or [None])[0]
        event_kind = (q.get("event_kind") or q.get("ek") or [None])[0]
        raw_min_cat = (q.get("min_catalyst") or [None])[0]
        min_catalyst: float | None = None
        if raw_min_cat is not None and str(raw_min_cat).strip() != "":
            try:
                min_catalyst = float(raw_min_cat)
            except ValueError:
                min_catalyst = None
        entity_id = (q.get("entity_id") or [None])[0]
        ticker = (q.get("ticker") or [None])[0]
        raw_excl = str((q.get("exclude_pr_csr") or ["0"])[0]).strip().lower()
        exclude_pr_csr = raw_excl in ("1", "true", "yes")
        event_type = (q.get("event_type") or [None])[0]
        return {
            "since_seq": since_seq,
            "limit": limit,
            "time_sensitivity": ts,
            "event_kind": event_kind,
            "min_catalyst": min_catalyst,
            "entity_id": entity_id,
            "ticker": ticker,
            "exclude_pr_csr": exclude_pr_csr,
            "event_type": event_type,
        }

    def _delivery_events(self, q: dict[str, list[str]]) -> dict:
        """Đọc luồng sự kiện giao hàng CDC từ bảng delivery_events của monocle.db.

        Args:
            q: Từ điển tham số truy vấn URL đã phân tách.

        Returns:
            Từ điển phản hồi gồm danh sách sự kiện, con trỏ next_seq và tổng số dòng.
        """
        from src.db.store import ArticleStore

        filters = self._parse_event_filters(q)
        since_seq = filters["since_seq"]
        db_file = self._monocle_db_file()
        if db_file is None:
            return {"events": [], "next_seq": since_seq, "count": 0}
        try:
            store = ArticleStore(db_path=db_file, init_schema=False)
            events = store.list_delivery_events(
                since_seq=since_seq,
                limit=filters["limit"],
                time_sensitivity=filters["time_sensitivity"],
                event_kind=filters["event_kind"],
                min_catalyst=filters["min_catalyst"],
                entity_id=filters["entity_id"],
                ticker=filters["ticker"],
                exclude_pr_csr=filters["exclude_pr_csr"],
                event_type=filters["event_type"],
            )
            next_seq = events[-1]["seq_id"] if events else since_seq
            return {"events": events, "next_seq": next_seq, "count": len(events)}
        except Exception:
            return {"events": [], "next_seq": since_seq, "count": 0}

    def _serve_sse(self, handler: BaseHTTPRequestHandler, url) -> None:
        """Phát luồng Server-Sent Events cho endpoint `/api/v1/events/stream`.

        Args:
            handler: Bộ xử lý HTTP đang mở kết nối tới client.
            url: Kết quả `urlparse` của đường dẫn yêu cầu.
        """
        from src.db.store import ArticleStore

        filters = self._parse_event_filters(parse_qs(url.query))
        cursor = filters["since_seq"]
        raw_last_id = handler.headers.get("Last-Event-ID")
        if raw_last_id is not None:
            try:
                cursor = int(str(raw_last_id).strip())
            except ValueError:
                pass

        try:
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
            handler.send_header("Cache-Control", "no-cache, no-store")
            handler.send_header("Connection", "keep-alive")
            handler.send_header("X-Accel-Buffering", "no")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.end_headers()
            handler.close_connection = True
            handler.wfile.write(b": connected\n\n")
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

        last_ping = time.monotonic()
        heartbeat_s = 15.0
        while not self._stop_event.is_set():
            events: list[dict] = []
            db_file = self._monocle_db_file()
            if db_file is not None:
                try:
                    store = ArticleStore(db_path=db_file, init_schema=False)
                    events = store.list_delivery_events(
                        since_seq=cursor,
                        limit=filters["limit"],
                        time_sensitivity=filters["time_sensitivity"],
                        event_kind=filters["event_kind"],
                        min_catalyst=filters["min_catalyst"],
                        entity_id=filters["entity_id"],
                        ticker=filters["ticker"],
                        exclude_pr_csr=filters["exclude_pr_csr"],
                        event_type=filters["event_type"],
                    )
                except Exception:
                    events = []
            try:
                if events:
                    for ev in events:
                        ev_type = ev.get("event_type") or "gold_ready"
                        payload_str = json.dumps(ev, ensure_ascii=False, default=str)
                        frame = f"id: {ev['seq_id']}\nevent: {ev_type}\ndata: {payload_str}\n\n"
                        handler.wfile.write(frame.encode("utf-8"))
                        cursor = int(ev["seq_id"])
                    handler.wfile.flush()
                    last_ping = time.monotonic()
                elif time.monotonic() - last_ping >= heartbeat_s:
                    handler.wfile.write(b": keepalive\n\n")
                    handler.wfile.flush()
                    last_ping = time.monotonic()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                break
            if self._stop_event.wait(1.5):
                break

    def _resolve_webhook_url(self) -> str:
        """Lấy URL webhook CDC từ biến môi trường hoặc cấu hình."""
        env_url = (os.environ.get("OPS_CDC_WEBHOOK_URL") or "").strip()
        if env_url:
            return env_url
        cr_cfg = self.cfg.get("control_room") if isinstance(self.cfg, dict) else None
        if isinstance(cr_cfg, dict):
            return str(cr_cfg.get("cdc_webhook_url") or "").strip()
        return ""

    def _webhook_loop(self, url: str) -> None:
        """Đẩy lô sự kiện CDC mới sang webhook cấu hình sẵn theo cơ chế best-effort."""
        from src.db.store import ArticleStore

        while not self._stop_event.is_set():
            db_file = self._monocle_db_file()
            if db_file is not None:
                try:
                    raw_cursor = self.store.get_state("cdc_webhook_seq", "0") or "0"
                    cursor = int(raw_cursor)
                except ValueError:
                    cursor = 0
                try:
                    store = ArticleStore(db_path=db_file, init_schema=False)
                    events = store.list_delivery_events(since_seq=cursor, limit=100)
                except Exception:
                    events = []
                if events and post_cdc_webhook(url, events):
                    self.store.set_state("cdc_webhook_seq", str(events[-1]["seq_id"]))
            if self._stop_event.wait(1.5):
                break

    def route_post(self, url) -> tuple[int, object]:
        """Xử lý một yêu cầu POST (chỉ quyết định đề xuất cải tiến).

        Args:
            url: Kết quả `urlparse` của đường dẫn.

        Returns:
            Cặp (mã HTTP, nội dung).
        """
        parts = url.path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "improvements"] and parts[2].isdigit():
            res = improve.decide(self.store, int(parts[2]), parts[3], actor="web",
                                 harness=self._harness)
            return (200 if res["ok"] else 409), res
        return 404, {"error": "không có đường dẫn này"}
