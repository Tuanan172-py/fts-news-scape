"""Run the control plane while the machine is awake: sensor, wave workflow, heartbeat, probes, supervisor and bot."""

from __future__ import annotations

import json
import threading
import time
import traceback
from dataclasses import asdict
from datetime import timedelta

from src.ops import commands, improve, mandate, notify, reports
from src.ops.breakers import Breakers
from src.ops.config import OpsPaths
from src.ops.order import PROVIDERS, load_order
from src.ops.present import alert_card
from src.ops.probes import (apply_edges, probe_analysis_lag, probe_capture, probe_capture_channels,
                            probe_coverage, probe_db, probe_dead_letter, probe_disk, probe_order,
                            probe_publish, probe_yield)
from src.ops.sensor import backlog_window, cooldown_active, decide, pick_backlog_date, read_pending
from src.ops.store import ACTIVE_WAVE_STATUSES, OpsStore, iso, now_vn, parse_iso
from src.ops.supervisor import CaptureSupervisor
from src.ops.wave_flow import WaveSpec, WaveSteps, _default_db_probe


def acquire_single_instance(path, *, grace_s: float = 45, poll_s: float = 3,
                            stop_event: threading.Event | None = None):
    """Acquire the single-instance daemon lock, waiting a grace period before giving up.

    After a restart through `schtasks /End` then `/Run`, the child process of the venv
    launcher still holds the lock for a few seconds after the launcher has died. Exiting on
    the first attempt would leave the system without a daemon until the next watchdog beat.

    Args:
        path: Lock file path.
        grace_s: Maximum number of seconds to wait.
        poll_s: Retry interval.
        stop_event: Stop event; when set, give up immediately.

    Returns:
        The acquired lock object, or None when another daemon still holds it after the grace period.
    """
    from src.core.proclock import SingleInstanceLock

    lock = SingleInstanceLock(path)
    deadline = time.monotonic() + max(0.0, grace_s)
    while True:
        if lock.acquire():
            return lock
        if time.monotonic() >= deadline:
            print(f"Daemon khác đang chạy ({lock.holder()}). Thoát.")
            return None
        if stop_event is not None:
            if stop_event.wait(poll_s):
                return None
        else:
            time.sleep(poll_s)


def repair_cap_reason(store: OpsStore, cfg: dict, wave_id: str) -> str | None:
    """Return the refusal reason when a wave has exceeded the total repair-round cap.

    Args:
        store: Operations store.
        cfg: Full configuration.
        wave_id: Wave identifier.

    Returns:
        Reason string, or None when a retry is still allowed. The total cap is twice
        `max_repair_rounds` (one initial workflow and one retry).
    """
    cap = 2 * int(cfg["wave"]["max_repair_rounds"])
    done = int(store.get_state(f"repair_rounds:{wave_id}", "0") or 0)
    if done >= cap:
        return (f"Đợt {wave_id} đã vá {done} vòng (trần {cap}). Bài còn thiếu không tự thử lại: "
                f"dùng /cancel {wave_id} rồi xử lý bằng chế độ chạy tay.")
    return None


class OpsDaemon:
    """Deterministic long-running orchestration process that consumes no tokens.

    Attributes:
        cfg: Full configuration.
        paths: Operations paths.
        secrets: Secrets (Telegram, healthchecks).
        store: Operations store.
        breakers: Per-provider breakers.
        steps: Wave step set.
        supervisor: Supervisor of the capture process.
        monocle_db: Path of the monocle database.
        tg: Telegram client, or None when no token is configured.
        chat_ids: Allow-listed Telegram chat identifiers.
        hc_url: Healthchecks ping URL, or None.
        control_room: Running ControlRoom, or None.
        stop_event: Event that stops all loops.
    """

    def __init__(self, cfg: dict, paths: OpsPaths, secrets: dict[str, str]) -> None:
        """Build the daemon without starting any thread.

        Args:
            cfg: Full configuration.
            paths: Operations paths.
            secrets: Secrets.
        """
        self.cfg = cfg
        self.paths = paths
        self.secrets = secrets
        self.store = OpsStore(paths.ops_db, log_dir=paths.log_dir,
                              dedup_minutes=int(cfg["alerts"]["dedup_minutes"]))
        self.breakers = Breakers(self.store, cfg["breaker"])
        self.steps = WaveSteps(self.store, cfg, paths)
        from src.core.config import resolve_db_path
        self.monocle_db = resolve_db_path()
        self.supervisor = CaptureSupervisor(self.store, cfg["supervisor"],
                                            self.monocle_db.parent / "capture.lock",
                                            paths.log_dir / "capture.log")
        token = secrets.get("NEWS_SCAPE_TG_TOKEN")
        self.tg = notify.TelegramClient(token) if token else None
        self.chat_ids = [c.strip() for c in secrets.get("NEWS_SCAPE_TG_CHAT_IDS", "").split(",")
                         if c.strip()]
        self.hc_url = secrets.get("NEWS_SCAPE_HC_URL")
        self.control_room = None
        self.stop_event = threading.Event()
        self._force_wave = threading.Event()
        self._diag_lock = threading.Lock()
        self._wave_lock = threading.Lock()
        self._locks: list = []
        self._dbos_ready = False
        self._last: dict[str, float] = {}

    # ── startup ──────────────────────────────────────────────────────────────
    def acquire_locks(self) -> bool:
        """Acquire the single-instance daemon lock and the wave lock shared with article_tick.

        Returns:
            False when another daemon is running.
        """
        grace = float((self.cfg.get("daemon") or {}).get("lock_grace_seconds", 45))
        lock = acquire_single_instance(self.paths.daemon_lock, grace_s=grace,
                                       stop_event=self.stop_event)
        if lock is None:
            return False
        self._locks.append(lock)
        from scripts.article_tick import PipelineLock

        plock = PipelineLock(self.paths.pipeline_lock)
        while not plock.acquire():
            self.store.emit("daemon.waiting_lock", "Chờ article_tick nhả .pipeline.lock",
                            level="warn")
            if self.stop_event.wait(60):
                return False
        self._locks.append(plock)
        return True

    def start_dbos(self) -> None:
        """Initialize DBOS, bind the step set and recover interrupted workflows."""
        from dbos import DBOS

        from src.ops import dbos_flow

        dbos_flow.init_dbos(self.paths)
        dbos_flow.bind(self.steps, self.cfg)
        DBOS.launch()
        self._dbos_ready = True
        self.reconcile(at_start=True)

    def reconcile(self, *, at_start: bool = False) -> None:
        """Mark FAILED any active wave whose workflow DBOS no longer runs.

        Runs at startup and on every sensor beat. A workflow that ended while `ops_waves` still
        records a running status (a step raised before it could finalize) would block the
        sensor forever without this reconciliation.

        Args:
            at_start: True when called right after daemon startup; a recovery event is then
                also recorded for a wave that is still running.
        """
        from dbos import DBOS

        w = self.store.active_wave("auto")
        if not w or not w["workflow_id"]:
            return
        status = DBOS.get_workflow_status(w["workflow_id"])
        if status is None or status.status in ("ERROR", "CANCELLED", "SUCCESS",
                                                "MAX_RECOVERY_ATTEMPTS_EXCEEDED"):
            # A SUCCESS workflow whose wave row is not finalized only happens when st_finalize
            # fails midway; treat it as FAILED so a human reviews it.
            fresh = self.store.wave(w["wave_id"])
            if fresh and fresh["status"] not in ACTIVE_WAVE_STATUSES:
                return
            why = status.status if status else "mất"
            self.store.upsert_wave(w["wave_id"], status="FAILED", finished_at=iso(),
                                   reason=f"Workflow {w['workflow_id']} không còn chạy ({why}).")
            self.store.emit("wave.failed", f"{w['wave_id']}: workflow {why}, đợt kẹt được "
                            f"đánh dấu FAILED", level="error", wave_id=w["wave_id"])
            self.store.alert("error", alert_card(
                "error", f"Đợt {w['wave_id']}: workflow dừng ({why}) khi đang ở {w['status']}",
                "bài của đợt vẫn được giữ chỗ, đợt mới không lấy các bài này",
                "bấm Chạy lại, hoặc Huỷ để nhả bài", f"/log 10 {w['wave_id']}"),
                dedup_key=f"wave:{w['wave_id']}:lost",
                             buttons=[[("Chạy lại", f"/retry {w['wave_id']}"),
                                       ("Huỷ, nhả bài", f"/cancel {w['wave_id']}")]])
        elif at_start:
            self.store.emit("wave.recovered", f"{w['wave_id']}: DBOS chạy tiếp từ bước cuối "
                            f"đã xong", wave_id=w["wave_id"])

    def announce_start(self) -> None:
        """Record the startup event and alert when the daemon restarts too frequently."""
        since = iso(now_vn() - timedelta(hours=1))
        with self.store.conn() as c:
            n = c.execute("SELECT COUNT(*) FROM ops_events WHERE kind = 'daemon.started' "
                          "AND ts >= ?", (since,)).fetchone()[0]
        self.store.emit("daemon.started", "ops_daemon khởi động", data={
            "telegram": bool(self.tg and self.chat_ids), "healthchecks": bool(self.hc_url)})
        if n >= 3:
            self.store.alert("critical", alert_card(
                "critical", f"ops_daemon khởi động lại {n + 1} lần trong 1 giờ",
                "đợt đang chạy có thể chậm và lệnh có thể bị mất",
                "tìm nguyên nhân trong ops_logs/daemon.out.log", "/log 20"),
                dedup_key="daemon:flapping")
        else:
            self.store.alert("info", "ops_daemon đã khởi động.", dedup_key="daemon:started")
        if not (self.tg and self.chat_ids):
            self.store.emit("telegram.unconfigured", "Chưa cấu hình Telegram: cảnh báo chỉ "
                            "nằm trong ops.db và console.", level="warn")

    # ── main loop ────────────────────────────────────────────────────────────
    def _due(self, name: str, every_s: float) -> bool:
        now = time.monotonic()
        last = self._last.get(name)
        if last is None or now - last >= every_s:
            self._last[name] = now
            return True
        return False

    def run_forever(self) -> int:
        """Run the daemon until a stop signal arrives.

        Returns:
            Exit code.
        """
        if not self.acquire_locks():
            return 3
        try:
            self.start_dbos()
            self.announce_start()
            self.start_control_room()
            threads = [threading.Thread(target=self._alert_loop, name="alerts", daemon=True),
                       threading.Thread(target=self._sensor_loop, name="sensor", daemon=True)]
            if self.tg and self.chat_ids:
                threads.append(threading.Thread(target=self._telegram_loop, name="telegram",
                                                daemon=True))
            for t in threads:
                t.start()
            while not self.stop_event.is_set():
                self.loop_once()
                self.stop_event.wait(2)
        finally:
            if self.control_room:
                self.control_room.stop()
            self.store.emit("daemon.stopped", "ops_daemon dừng", level="warn")
            notify.drain_alerts(self.store, self.tg, self.chat_ids)
            if self._dbos_ready:
                from dbos import DBOS
                try:
                    DBOS.destroy(destroy_registry=False)
                except Exception:  # noqa: BLE001
                    pass
            for lock in reversed(self._locks):
                lock.release()
        return 0

    def loop_once(self) -> None:
        """Run one beat of the main loop; partial failures are recorded and never kill the daemon."""
        for name, every, fn in (
            ("commands", 2, self.drain_commands),
            ("heartbeat", self.cfg["heartbeat"]["interval_seconds"], self.heartbeat),
            ("supervisor", 15, self.supervise),
            ("probes", 60, self.run_probes),
            ("digest", 30, self.digest_tick),
            ("mandate", 600, self.mandate_tick),
            ("improve", 3600, self.improve_tick),
            ("publish", 600, self.publish_tick),
            ("research", 60, self.research_tick),
        ):
            if self._due(name, every):
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    self.store.emit(f"daemon.{name}_error", f"{name}: {exc}", level="error",
                                    data={"trace": traceback.format_exc()[-2000:]})

    def start_control_room(self) -> None:
        """Open the Control Room on 127.0.0.1 when the configuration enables it."""
        cr = self.cfg["control_room"]
        if not cr.get("enabled"):
            return
        from src.ops.control_room import ControlRoom

        self.control_room = ControlRoom(self.store, self.cfg, self.paths, self.breakers)
        if not self.control_room.start():
            self.control_room = None

    def mandate_tick(self) -> None:
        """Renew the mandate when it nears expiry and the system is healthy (D-A)."""
        mandate.maybe_renew(self.store, self.cfg, self.paths)

    def improve_tick(self) -> None:
        """Scan traces and KPIs to add improvement proposals to the inbox (D-E)."""
        improve.sync(self.store, self.cfg)

    def heartbeat(self) -> None:
        """Record the local heartbeat and ping the off-machine dead-man check."""
        self.store.set_state("heartbeat_at", iso())
        w = self.store.active_wave()
        body = f"active={w['wave_id'] if w else '-'} capture={self.supervisor.mode}"
        notify.ping_healthcheck(self.hc_url, "", body)

    def supervise(self) -> None:
        """Keep the capture process alive."""
        mode = self.supervisor.tick()
        self.store.set_state("capture_mode", mode)

    def run_probes(self) -> None:
        """Measure health and emit alerts on state edges."""
        p = self.cfg["probes"]
        results = [probe_capture(self.monocle_db, p)]
        # The write probe contends for the monocle.db write lock; while a wave runs (especially
        # during DB load) it both competes for the lock and raises false red alerts. The wave
        # preflight has already tested writing.
        if not self.store.active_wave():
            results.append(probe_db(_default_db_probe))
        results += [probe_disk(self.paths.data_dir, float(self.cfg["wave"]["min_free_gb"])),
                    probe_dead_letter(self.monocle_db, self.store,
                                      int(p["dead_letter_alert_delta"])),
                    probe_coverage(self.monocle_db),
                    probe_capture_channels(
                        self.monocle_db,
                        paused=(p.get("capture_channels") or {}).get("paused")),
                    probe_yield(self.monocle_db, p.get("yield")),
                    probe_analysis_lag(
                        self.monocle_db,
                        p.get("analysis_lag"),
                        exclude=self.store.excluded_article_ids(
                            int(self.cfg["wave"]["max_attempts_per_article"])
                        ),
                    ),
                    probe_order(self.paths.standing_order)]
        pcfg = self.cfg.get("publish") or {}
        if pcfg.get("enabled"):
            from src.export.publisher import publish_target
            probe_min = int(pcfg.get("write_probe_interval_minutes", 360))
            do_write = probe_min > 0 and self._due("publish_write_probe", probe_min * 60)
            results.append(probe_publish(publish_target(), pcfg, write_test=do_write))
        rcfg = self.cfg.get("research_publish") or {}
        if rcfg.get("enabled"):
            from src.research_db.production import PublishError, resolve_target
            try:
                rtarget = resolve_target()
            except PublishError:
                rtarget = None
            results.append(probe_publish(rtarget, rcfg, name="research", write_test=False))
        apply_edges(self.store, results)

    def publish_tick(self) -> None:
        """Publish yesterday to SharePoint once a day on a separate thread (ADR 0020).

        Runs only when `publish.enabled` is on, `NEWS_SCAPE_PUBLISH_DIR` has a value and
        `publish.hour` has passed. A day that reached `ok` is not run again; a failure only
        records an event and the next beat continues.
        """
        cfg = self.cfg.get("publish") or {}
        from src.export.publisher import publish_day, publish_target
        if not cfg.get("enabled") or publish_target() is None:
            return
        now = now_vn()
        if now.hour < int(cfg.get("hour", 1)):
            return
        day = now.date() - timedelta(days=1)
        key = f"publish:{day.isoformat()}"
        if self.store.get_state(key) == "ok" or getattr(self, "_publishing", False):
            return
        self._publishing = True

        def work() -> None:
            try:
                res = publish_day(
                    day,
                    keep_review_days=int(cfg.get("keep_review_days", 7)),
                    include_review=bool(cfg.get("include_review", True)),
                )
                self.store.set_state(key, res.status)
                level = {"ok": "info", "partial": "warn", "disabled": "info"}.get(
                    res.status, "error")
                self.store.emit(f"publish.{res.status}", res.message, level=level,
                                data=res.to_dict())
            finally:
                self._publishing = False

        threading.Thread(target=work, name="publisher", daemon=True).start()

    def research_tick(self) -> None:
        """Publish gated articles to production FRA - Data/news at Research slots (ADR-0030).

        Slot, catch-up and express rules live in `src.research_db.schedule`; the publish runs
        on its own thread and a failure leaves its slots open for the next beat.
        """
        cfg = self.cfg.get("research_publish") or {}
        if not cfg.get("enabled") or getattr(self, "_research_running", False):
            return
        from src.research_db import production, schedule

        last_raw = self.store.get_state(schedule.LAST_PUBLISH_KEY)
        last = parse_iso(last_raw) if last_raw else None
        decision = schedule.decide(
            now_vn(), cfg, is_done=lambda k: bool(self.store.get_state(k)),
            wave_active=bool(self.store.active_wave()), last_publish_at=last,
            urgent_since=lambda t: production.urgent_since(
                self.monocle_db, t.isoformat(timespec="seconds")))
        if decision is None:
            return
        self._research_running = True

        def work() -> None:
            try:
                res = production.publish(self.monocle_db, reason=decision.reason)
                if res.status in ("published", "unchanged") and not res.failed:
                    stamp = iso()
                    for key in decision.slot_keys:
                        self.store.set_state(key, stamp)
                    self.store.set_state(schedule.LAST_PUBLISH_KEY,
                                         now_vn().isoformat(timespec="seconds"))
                ok = res.status in ("published", "unchanged") and not res.failed
                level = "info" if ok else "error"
                self.store.emit(f"research.{res.status}", res.message, level=level,
                                data=res.to_dict())
                if ok and cfg.get("urgent_alerts", True):
                    self._urgent_alert(production)
                if ok:
                    self._watchlist_alert()
            finally:
                self._research_running = False

        threading.Thread(target=work, name="research-publisher", daemon=True).start()

    def _urgent_alert(self, production) -> None:
        """Queue one Telegram alert for urgent stories that just reached production (ADR-0033).

        Args:
            production: The `src.research_db.production` module.
        """
        key = "research:urgent_alert_synced_at"
        try:
            text, mark = production.urgent_digest(self.store.get_state(key))
        except Exception as exc:  # noqa: BLE001 — an alert failure must not fail the publish
            self.store.emit("research.urgent_alert_failed", str(exc)[:300], level="warn")
            return
        if text:
            self.store.alert("news", text, dedup_key=f"news:{mark}")
        if mark:
            self.store.set_state(key, mark)

    def _watchlist_alert(self) -> None:
        """Dispatch per-user watchlist Telegram notifications through the isolated subscriber bot."""
        wcfg = self.cfg.get("watchlist_alerts") or {}
        if not wcfg.get("enabled", True):
            return
        try:
            from src.ops.watchlist_alerts import dispatch_watchlist_alerts

            res = dispatch_watchlist_alerts(
                self.store,
                cfg=wcfg,
                secrets=self.secrets,
            )
            if res.get("sent"):
                self.store.emit(
                    "watchlist.alerted",
                    f"Đã đẩy {res['sent']} cảnh báo watchlist tới {res['users_notified']} người dùng.",
                    data=res,
                )
        except Exception as exc:  # noqa: BLE001 — subscriber notifications must not fail research_tick
            self.store.emit("watchlist.alert_error", str(exc)[:300], level="warn")

    def digest_tick(self) -> None:
        """Send the digest at the configured times, once per time slot per day."""
        now = now_vn()
        for t in self.cfg["digest"]["times"]:
            hh, mm = (int(x) for x in t.split(":"))
            key = f"digest:{now.date().isoformat()}:{t}"
            due = (now.hour, now.minute) >= (hh, mm) and (now.hour * 60 + now.minute) - (hh * 60 + mm) < 30
            if due and not self.store.get_state(key):
                self.store.set_state(key, iso())
                self.store.alert("digest", reports.digest_text(self.store, self.paths,
                                                               self.breakers))

    # ── sensor and waves ─────────────────────────────────────────────────────
    def _sensor_loop(self) -> None:
        # The article selector of article_pack reads full article content and takes a few
        # seconds per pass; it runs on its own thread so commands, heartbeat and probes do not wait.
        interval = float(self.cfg["sensor"]["interval_seconds"])
        while not self.stop_event.is_set():
            try:
                with self._wave_lock:
                    self.sensor_tick()
            except Exception as exc:  # noqa: BLE001
                self.store.emit("daemon.sensor_error", f"sensor: {exc}", level="error",
                                data={"trace": traceback.format_exc()[-2000:]})
            self._force_wave.wait(interval)

    def sensor_tick(self) -> None:
        """Evaluate conditions and open a new wave or resume a wave waiting on a provider."""
        force = self._force_wave.is_set()
        self._force_wave.clear()
        if self._dbos_ready:
            self.reconcile()
        if self.store.active_wave("auto"):
            # An automatic wave is active, so no new wave opens and the full article table is
            # not re-read on the operational DB (the selector is heavy and the running wave needs the DB more).
            return
        t0 = time.monotonic()
        max_att = int(self.cfg["wave"]["max_attempts_per_article"])
        exclude = self.store.excluded_article_ids(max_att)
        hot_win_h = float(self.cfg["sensor"].get("hot_window_hours", 6.0))
        reading = read_pending(self.monocle_db, int(self.cfg["sensor"]["lookback_days"]),
                               with_backlog=self._due("backlog", 1800), exclude=exclude,
                               hot_window_hours=hot_win_h)
        if self._reap_stale_parked_waves(hot_pending=reading.hot_count > 0):
            exclude = self.store.excluded_article_ids(max_att)
            reading = read_pending(self.monocle_db, int(self.cfg["sensor"]["lookback_days"]),
                                   with_backlog=False, exclude=exclude,
                                   hot_window_hours=hot_win_h)
        fire, rule, reason = decide(reading, self.cfg["sensor"], force=force)
        cached = json.loads(self.store.get_state("sensor:last") or "{}")
        snapshot = {"at": iso(), "per_date": reading.per_date, "total": reading.total,
                    "oldest_age_min": reading.oldest_age_minutes(),
                    "hot_count": reading.hot_count,
                    "oldest_hot_age_min": reading.oldest_hot_age_minutes(),
                    "backlog_all": reading.backlog_all if reading.backlog_all is not None
                    else cached.get("backlog_all"), "reason": reason,
                    "excluded": len(exclude), "took_s": round(time.monotonic() - t0, 1)}
        self.store.set_state("sensor:last", json.dumps(snapshot, ensure_ascii=False))

        if self.paths.kill_switch.exists():
            return
        if self.store.get_state("paused") == "1" and not force:
            return
        until = self.store.get_state("cooldown_until")
        if not force and cooldown_active(until):
            if self.store.get_state("cooldown_noted") != until:
                self.store.set_state("cooldown_noted", until)
                self.store.emit("sensor.cooldown", f"Nghỉ mở đợt mới đến {until[11:16]} sau đợt hỏng.",
                                actor="sensor")
            return
        if not self._dbos_ready:
            return
        order = load_order(self.paths.standing_order)
        level = order.effective_level()
        for w in self.store.parked_for_breaker():
            if level == "L0":
                # Automatic retry also spends tokens: without a standing order, do nothing.
                break
            orig_provider = w["provider"] or order.provider
            resume_provider: str | None = None
            allowed, _ = self.breakers.allow(orig_provider)
            if orig_provider != order.provider and self.breakers.allow(order.provider)[0]:
                resume_provider = order.provider
            elif allowed:
                resume_provider = orig_provider
            elif order.failover == "auto":
                resume_provider = self._pick_fallback_provider(orig_provider, preferred=order.provider)
            if resume_provider:
                blocked = repair_cap_reason(self.store, self.cfg, w["wave_id"])
                if blocked:
                    self.store.upsert_wave(w["wave_id"], resume_on_breaker=0)
                    self.store.emit("wave.retry_refused", f"{w['wave_id']}: {blocked}",
                                    level="warn", wave_id=w["wave_id"])
                    self.store.alert(
                        "warn",
                        alert_card(
                            "warn",
                            f"Đợt {w['wave_id']} đã chạm trần vòng vá, dừng tự chạy lại",
                            "bài của đợt vẫn giữ chỗ cho tới khi huỷ; các bài chờ khác tiếp tục bình thường",
                            f"dùng /cancel {w['wave_id']} để trả bài về hàng chờ",
                            "/status",
                        ),
                        dedup_key=f"retry_refused:{w['wave_id']}",
                        buttons=[[("Huỷ đợt", f"/cancel {w['wave_id']}"), ("Trạng thái", "/status")]],
                    )
                    continue
                if resume_provider != orig_provider:
                    self.store.emit(
                        "provider.failover",
                        f"{w['wave_id']}: chuyển đợt tạm dừng từ {orig_provider} → {resume_provider}",
                        level="warn",
                        wave_id=w["wave_id"],
                    )
                else:
                    self.store.emit("wave.auto_resume", f"{w['wave_id']}: provider hồi phục, "
                                    f"chạy tiếp", wave_id=w["wave_id"])
                self._retry_wave_locked(w["wave_id"], provider_override=resume_provider)
                return
        target = reading.preferred_target_date(rule)
        if not fire:
            backlog = self._backlog_target(exclude)
            if backlog is None:
                return
            target, n = backlog
            rule = "T4"
            reason = f"Xử lý tồn đọng {target} ({n} bài chờ, ngoài phạm vi theo dõi)."
        provider = order.provider
        allowed, st = self.breakers.allow(provider)
        if not allowed:
            healthy_other = self._pick_fallback_provider(provider)
            if order.failover == "auto" and healthy_other:
                self.store.emit("provider.failover", f"{provider} OPEN → chuyển {healthy_other}",
                                level="warn")
                provider = healthy_other
            else:
                other = healthy_other or next(p for p in PROVIDERS if p != provider)
                if order.failover == "ask":
                    self.store.alert("warn", alert_card(
                        "warn", f"Đủ điều kiện mở đợt nhưng {provider} đang mở ({st.reason})",
                        "đợt mới chưa mở được", f"chuyển sang {other} hoặc chờ breaker tự đóng",
                        "/status"),
                                     dedup_key=f"failover:ask:{provider}",
                                     buttons=[[(f"Dùng {other}", f"/provider {other}"),
                                               ("Chờ", "/status")]])
                return
        if level == "L0" and not force:
            self.store.alert("warn", alert_card(
                "warn", f"Đủ điều kiện mở đợt ({reason}) nhưng chưa có mandate",
                "bài chờ tăng dần, không có đợt nào tự chạy",
                "cấp mandate bằng nút bên dưới, hoặc gõ /level L1", "/status"),
                             dedup_key=f"l0:{now_vn():%Y%m%d%H}",
                             buttons=[[("Cấp mandate L1", "/level L1")]])
            return
        self.open_wave(target or now_vn().date().isoformat(),
                       rule, level, provider, order.digest(), reason)

    def _reap_stale_parked_waves(self, *, hot_pending: bool) -> int:
        """Salvage and cancel stale PARKED waves so reserved articles return to active waves.

        Releases waves parked with `resume_on_breaker = 0` once their parked duration exceeds
        `wave.parked_auto_release_minutes`, and waves parked longer than
        `wave.parked_max_hold_minutes` when hot intraday articles are waiting.

        Args:
            hot_pending: Whether fresh intraday articles are currently awaiting analysis.

        Returns:
            Number of parked waves salvaged and cancelled.
        """
        wcfg = self.cfg.get("wave") or {}
        rel_min = float(wcfg.get("parked_auto_release_minutes", 60))
        hold_min = float(wcfg.get("parked_max_hold_minutes", 240))
        if rel_min <= 0 and hold_min <= 0:
            return 0
        now = now_vn()
        with self.store.conn() as c:
            parked_rows = c.execute(
                "SELECT wave_id, resume_on_breaker, updated_at, finished_at, opened_at "
                "FROM ops_waves WHERE status = 'PARKED' ORDER BY opened_at"
            ).fetchall()
        released = 0
        for row in parked_rows:
            ref_ts = (
                parse_iso(row["finished_at"])
                or parse_iso(row["updated_at"])
                or parse_iso(row["opened_at"])
            )
            if ref_ts is None:
                continue
            age_min = (now - ref_ts).total_seconds() / 60.0
            no_resume = int(row["resume_on_breaker"] or 0) == 0
            if no_resume and rel_min > 0 and age_min >= rel_min:
                self.steps.salvage_parked_wave(
                    row["wave_id"],
                    reason=f"Tự động giải cứu đợt PARKED dừng chờ sau {age_min:.0f} phút.",
                    refund_attempts=True,
                )
                released += 1
            elif hot_pending and hold_min > 0 and age_min >= hold_min:
                self.steps.salvage_parked_wave(
                    row["wave_id"],
                    reason=f"Giải cứu đợt PARKED giữ bài {age_min:.0f} phút để nhường làn nóng.",
                    refund_attempts=True,
                )
                released += 1
        return released

    def _backlog_target(self, exclude: set[str]) -> tuple[str, int] | None:
        """Pick the backlog date for rule T4, at most once per `backlog.pick_every_seconds`.

        Args:
            exclude: Article identifiers to skip.

        Returns:
            (date, pending count) inside the backlog window, otherwise None.
        """
        scfg = self.cfg["sensor"]
        bcfg = scfg.get("backlog") or {}
        every = int(bcfg.get("pick_every_seconds", 600))
        if not backlog_window(now_vn(), bcfg) or not self._due("backlog_pick", every):
            return None
        picked = pick_backlog_date(self.monocle_db, int(scfg["lookback_days"]), exclude=exclude,
                                   as_range=True)
        self.store.set_state("sensor:backlog", json.dumps(
            {"at": iso(), "date": picked[0] if picked else None,
             "pending": picked[1] if picked else 0}, ensure_ascii=False))
        return picked

    def open_wave(self, target_date: str, trigger: str, level: str, provider: str,
                  order_hash: str, reason: str) -> str:
        """Write the wave row and start the workflow.

        Args:
            target_date: Publication date to process.
            trigger: Trigger rule.
            level: Autonomy level applied to the wave.
            provider: Runner.
            order_hash: Hash of the standing order.
            reason: Trigger reason.

        Returns:
            Wave identifier.
        """
        from src.ops import dbos_flow

        base = f"W{now_vn():%m%d%H%M}"
        wave_id, i = base, 0
        while self.store.wave(wave_id) or (self.steps.task_dir / f"wave_{wave_id}.json").exists():
            i += 1
            wave_id = f"{base}{chr(96 + i)}"
        spec = WaveSpec(wave_id, target_date, trigger, level, provider, 0, order_hash)
        self.store.upsert_wave(wave_id, workflow_id=spec.workflow_id, status="SENSED",
                               trigger=trigger, target_date=target_date, level=level,
                               provider=provider, attempt=0)
        msg = f"Mở đợt {wave_id} ({target_date}, {provider}, {level}): {reason}"
        self.store.emit("wave.opened", msg, wave_id=wave_id, data=asdict(spec))
        if self.cfg["alerts"].get("push_wave_info"):
            self.store.alert("info", msg)
        dbos_flow.start_wave(spec)
        return wave_id

    # ── command actions ──────────────────────────────────────────────────────
    def request_wave(self) -> str:
        """Ask the sensor to open a wave on the next beat.

        Returns:
            Message for the operator.
        """
        if self.store.active_wave("auto"):
            return "Đang có đợt tự động chạy; mỗi luồng tối đa một đợt."
        self._force_wave.set()
        return "Đã yêu cầu mở đợt; sensor xử lý trong vài giây."

    def retry_wave(self, wave_id: str) -> str:
        """Re-run a wave from the failed step with a new workflow under the same wave id.

        Args:
            wave_id: Wave identifier.

        Returns:
            Message for the operator.
        """
        if self._wave_lock.acquire(timeout=30):
            try:
                return self._retry_wave_locked(wave_id)
            finally:
                self._wave_lock.release()
        return "Sensor đang bận, thử lại sau ít giây."

    def _pick_fallback_provider(
        self,
        failed_provider: str,
        *,
        preferred: str | None = None,
    ) -> str | None:
        """Select the highest-ranked healthy provider distinct from `failed_provider`.

        Args:
            failed_provider: Provider whose breaker is currently open.
            preferred: Optional preferred provider checked before the remaining ranked order.

        Returns:
            First provider whose breaker allows calls, or None when all backups are open.
        """
        candidates: list[str] = []
        if preferred and preferred != failed_provider and preferred in PROVIDERS:
            candidates.append(preferred)
        for prov in PROVIDERS:
            if prov != failed_provider and prov not in candidates:
                candidates.append(prov)
        for prov in candidates:
            if self.breakers.allow(prov)[0]:
                return prov
        return None

    def _retry_wave_locked(self, wave_id: str, *, provider_override: str | None = None) -> str:
        from src.ops import dbos_flow

        w = self.store.wave(wave_id)
        if not w:
            return f"Không có đợt {wave_id}."
        if w["status"] not in ("PARKED", "FAILED", "CANCELLED"):
            return f"Đợt {wave_id} đang {w['status']}, không chạy lại được."
        active = self.store.active_wave("auto")
        if active:
            return f"Đang có đợt tự động {active['wave_id']} chạy."
        blocked = repair_cap_reason(self.store, self.cfg, wave_id)
        if blocked:
            self.store.upsert_wave(wave_id, resume_on_breaker=0)
            self.store.emit("wave.retry_refused", f"{wave_id}: {blocked}", level="warn",
                            wave_id=wave_id)
            return blocked
        order = load_order(self.paths.standing_order)
        attempt = int(w["attempt"] or 0) + 1
        # Only a human can reach this function when the standing order is L0 (the sensor does
        # not retry at L0), so the retry is an explicit human decision.
        level = "L1"
        orig_provider = w["provider"] or order.provider
        if provider_override:
            target_provider = provider_override
        elif orig_provider != order.provider and self.breakers.allow(order.provider)[0]:
            target_provider = order.provider
        elif not self.breakers.allow(orig_provider)[0] and order.failover == "auto":
            target_provider = self._pick_fallback_provider(orig_provider, preferred=order.provider) or orig_provider
        else:
            target_provider = orig_provider
        spec = WaveSpec(wave_id, w["target_date"], "retry", level,
                        target_provider, attempt, order.digest())
        self.store.set_state(f"cancel:{wave_id}", None)
        self.store.upsert_wave(wave_id, status="SENSED", attempt=attempt,
                               provider=target_provider,
                               workflow_id=spec.workflow_id, reason=None, finished_at=None,
                               resume_on_breaker=0)
        self.store.emit("wave.retry", f"{wave_id}: chạy lại lần {attempt} ({target_provider})",
                        wave_id=wave_id)
        dbos_flow.start_wave(spec)
        return f"Đã chạy lại {wave_id} (lần {attempt}, {target_provider})."

    def diagnose_async(self, wave_id: str | None) -> str:
        """Run ops-sentinel on a background thread and deliver the result through the outbox.

        Args:
            wave_id: Wave to diagnose.

        Returns:
            Immediate message for the operator.
        """
        if not self._diag_lock.acquire(blocking=False):
            return "Sentinel đang chẩn đoán một yêu cầu khác."

        def work() -> None:
            from src.ops.sentinel import diagnose

            try:
                d = diagnose(self.store, self.breakers, self.paths.log_dir, wave_id)
                text = (f"Sentinel{' · ' + wave_id if wave_id else ''}: {d.summary}\n"
                        + "".join(f"• {c}\n" for c in d.causes)
                        + f"Đề xuất: {d.command} — {d.rationale}")
                buttons = [[(f"Chạy {d.command}", d.command)]] if d.command != "none" else None
                self.store.alert("info", text, buttons=buttons)
            finally:
                self._diag_lock.release()

        threading.Thread(target=work, name="sentinel", daemon=True).start()
        return "Sentinel đang chẩn đoán; kết quả gửi sau ít phút."

    def capture_restart(self) -> str:
        """Clear the supervisor give-up state so it retries starting morninger.

        Returns:
            Message for the operator.
        """
        self.supervisor.reset()
        return "Supervisor sẽ thử khởi động lại morninger ở nhịp kế tiếp."

    # ── operator channel ─────────────────────────────────────────────────────
    def drain_commands(self) -> None:
        """Process commands the ops console placed in the inbox."""
        for row in self.store.pending_commands():
            reply = commands.execute(row["text"], self, actor=row["actor"])
            self.store.finish_command(row["id"], reply.text)

    def _alert_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                notify.drain_alerts(self.store, self.tg, self.chat_ids)
            except Exception as exc:  # noqa: BLE001
                self.store.emit("alerts.error", str(exc), level="warn")
            self.stop_event.wait(3)

    def _telegram_loop(self) -> None:
        offset = int(self.store.get_state("tg_offset", "0") or 0)
        timeout = int(self.cfg["telegram"]["poll_timeout_seconds"])
        while not self.stop_event.is_set():
            try:
                updates = self.tg.get_updates(offset, timeout)
            except Exception as exc:  # noqa: BLE001 — flaky network: pause, then retry
                self.store.emit("telegram.poll_error", str(exc)[:200], level="debug")
                self.stop_event.wait(15)
                continue
            for up in updates:
                offset = int(up["update_id"]) + 1
                self.store.set_state("tg_offset", str(offset))
                try:
                    self._handle_update(up)
                except Exception as exc:  # noqa: BLE001
                    self.store.emit("telegram.handle_error", str(exc)[:300], level="warn")

    def _authorized(self, chat: dict, sender: dict) -> bool:
        """Accept commands only in a private chat from a sender whose id is on the allow-list.

        In a private chat the chat id equals the sender id. Groups are rejected even when the
        group id is on the list, because every group member can press the buttons.

        Args:
            chat: Telegram `chat` object.
            sender: Telegram `from` object.

        Returns:
            True when authorized.
        """
        chat_id = str(chat.get("id", ""))
        return (chat.get("type") == "private" and chat_id in self.chat_ids
                and str(sender.get("id", "")) == chat_id)

    def _handle_update(self, up: dict) -> None:
        if "callback_query" in up:
            cq = up["callback_query"]
            chat_obj = cq.get("message", {}).get("chat", {})
            chat = str(chat_obj.get("id", ""))
            text = cq.get("data", "")
            if not self._authorized(chat_obj, cq.get("from") or {}):
                self.store.emit("telegram.unauthorized", f"callback từ {chat}", level="warn")
                return
            reply = commands.execute(text, self, actor="telegram")
            self.tg.answer_callback(cq["id"], text)
            self.tg.send(chat, reply.text, buttons=reply.buttons or None)
            return
        msg = up.get("message") or {}
        chat_obj = msg.get("chat", {})
        chat = str(chat_obj.get("id", ""))
        text = msg.get("text", "")
        if not self._authorized(chat_obj, msg.get("from") or {}):
            self.store.emit("telegram.unauthorized", f"tin nhắn từ chat {chat}", level="warn")
            return
        if not text.startswith("/"):
            text = "/help"
        reply = commands.execute(text, self, actor="telegram")
        self.tg.send(chat, reply.text, buttons=reply.buttons or None)


def heartbeat_is_stale(store: OpsStore, max_age_s: float = 180) -> bool:
    """Report whether the daemon heartbeat is too old.

    Args:
        store: Operations store.
        max_age_s: Threshold in seconds.

    Returns:
        True when no heartbeat exists or it is too old.
    """
    ts = parse_iso(store.get_state("heartbeat_at"))
    return ts is None or (now_vn() - ts).total_seconds() > max_age_s
