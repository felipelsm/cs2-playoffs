"""Main window: tournament picker, clickable bracket, live Monte Carlo odds."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox,
    QProgressBar, QPushButton, QSplitter, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from core import hltv
from core.presets import PRESETS
from core.session import Session, TournamentConfig, FORMATS
from core.tournaments import run_monte_carlo, place_bounds
from core.mc_pool import MCPool
from core import store
from core.calibrate import auto_weights
from core.model import Weights

from . import workers
from .bracket import StageView, stage_kind, total_rounds
from .dialogs import TeamsDialog, ModelDialog
from .results import ResultsPanel
from .busy import BusyOverlay
from .browse import BrowseDialog, BacktestDialog
from . import web_fetch
from core import evaluate

HELP = """<b>How it works</b><br><br>
<b>Data</b>: Valve Regional Standings (official GitHub) give every team's VRS points and the last 6 months
of matches. If HLTV is reachable, results played after the latest VRS snapshot are added.<br><br>
<b>Parameters are automatic</b>: the app back-tests the last few monthly VRS snapshots (features as of one
month, results of the next) and fits every weight by maximum likelihood. Open <i>Model</i> to see the fitted
values and each team's auto parameters, or override them.<br><br>
<b>Rating</b> = VRS points + form + vs top 20 + results vs VRS expectation − cold − fatigue + manual.<br>
In playoff stages each team also gets its <b>playoff dropoff</b>: how its results in the last days of events
(where playoffs happen) compare with the rest, shrunk toward 0 for small samples.<br><br>
<b>Map win %</b> = 1 / (1 + 10^((rating B − rating A) / (scale × temperature))).<br>
Bo3 = p²(3 − 2p), Bo5 = p³(10 − 15p + 6p²). Bo1 temperature &gt; Bo3 &gt; Bo5 by default.<br><br>
<b>Bracket</b>: click a team to make it win, click again to clear. Swiss pairings follow Valve's rulebook
(1v9 opener, Buchholz, priority table, Bo3 for advancement/elimination). The Monte Carlo keeps your picks
locked and simulates everything else.
"""


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CS2 Tournament Simulator")
        self.resize(1560, 920)
        self.s = Session()
        self.live_s = self.s
        self._jobs = set()
        self._bt_dialog = None
        self._mc_token = 0
        self._busy = False
        self._last_pending = None
        self._hltv_events = []
        self.views: dict[str, StageView] = {}

        root = QWidget(); root.setObjectName("root")
        v = QVBoxLayout(root)
        v.setContentsMargins(10, 8, 10, 4)

        # --- row 1: tournament
        r1 = QHBoxLayout()
        self.tour = QComboBox(); self.tour.setMinimumWidth(380)
        self.tour.activated.connect(self._tour_chosen)
        r1.addWidget(QLabel("Tournament")); r1.addWidget(self.tour)
        self.btn_hltv = QPushButton("Tournaments…"); self.btn_hltv.clicked.connect(self._browse)
        self.btn_hltv.setToolTip("Upcoming and past events from HLTV")
        r1.addWidget(self.btn_hltv)
        self.btn_bt = QPushButton("Backtest…"); self.btn_bt.clicked.connect(lambda: self._open_backtest(None))
        self.btn_bt.setToolTip("Run past events and score how accurate the predictions were")
        r1.addWidget(self.btn_bt)
        self.btn_teams = QPushButton("Format && teams…"); self.btn_teams.clicked.connect(self._edit_teams)
        r1.addWidget(self.btn_teams)
        self.btn_model = QPushButton("Model && chaos…"); self.btn_model.clicked.connect(self._edit_model)
        r1.addWidget(self.btn_model)
        self.use_hltv = QCheckBox("Use HLTV for recent results"); self.use_hltv.setChecked(True)
        r1.addWidget(self.use_hltv)
        r1.addStretch(1)
        self.title = QLabel(""); self.title.setObjectName("h1")
        r1.addWidget(self.title)
        v.addLayout(r1)

        # --- row 2: picks + MC
        r2 = QHBoxLayout()
        for txt, fn in (("Favorites win round", lambda: self._fill("fav")),
                        ("Random round", lambda: self._fill("rand")),
                        ("Random rest", self._fill_all),
                        ("Expected stage", self._fill_expected),
                        ("Undo round", self._undo),
                        ("Clear picks", self._clear)):
            b = QPushButton(txt); b.clicked.connect(fn); r2.addWidget(b)
            if txt == "Expected stage":
                b.setToolTip("Fill the rest of the current stage so it follows the last Monte Carlo's expected "
                             "results (team with more expected wins in the stage wins). Then pick the next stage by hand.")
        self.btn_picks = QToolButton(); self.btn_picks.setText("Saved picks ▾")
        self.btn_picks.setPopupMode(QToolButton.InstantPopup)
        self.btn_picks.setToolTip("Save versions of your picks and load them later, e.g. to follow a "
                                  "tournament day by day and update your bracket")
        self.picks_menu = QMenu(self.btn_picks)
        self.picks_menu.aboutToShow.connect(self._build_picks_menu)
        self.btn_picks.setMenu(self.picks_menu)
        r2.addWidget(self.btn_picks)
        self.btn_actual = QPushButton("Actual results")
        self.btn_actual.setToolTip("Fill the bracket with what really happened")
        self.btn_actual.clicked.connect(self._fill_actual)
        self.btn_actual.setVisible(False)
        r2.addWidget(self.btn_actual)
        self.pick_lbl = QLabel(""); self.pick_lbl.setObjectName("muted")
        r2.addWidget(self.pick_lbl)
        r2.addStretch(1)
        self.lock = QCheckBox("Lock my picks"); self.lock.setChecked(True)
        self.lock.toggled.connect(lambda _: self._mark_outdated())
        r2.addWidget(self.lock)
        self.sims = QComboBox(); self.sims.addItems(["5,000", "10,000", "25,000", "50,000", "100,000"])
        self.sims.setCurrentIndex(1)
        r2.addWidget(self.sims)
        self.btn_run = QPushButton("Run Monte Carlo"); self.btn_run.setObjectName("primary")
        self.btn_run.clicked.connect(lambda: self._run_mc(int(self.sims.currentText().replace(",", ""))))
        r2.addWidget(self.btn_run)
        self.btn_pause = QPushButton("Pause"); self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._toggle_pause)
        r2.addWidget(self.btn_pause)
        self.btn_stop = QPushButton("Stop"); self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._cancel_mc)
        r2.addWidget(self.btn_stop)
        self.prog = QProgressBar(); self.prog.setMaximumWidth(180); self.prog.setRange(0, 100)
        self.prog.setValue(0); self.prog.setFormat("Not run yet")
        r2.addWidget(self.prog)
        v.addLayout(r2)

        # --- body
        split = QSplitter(Qt.Horizontal)
        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self._tab_changed)
        split.addWidget(self.tabs)
        self.results = ResultsPanel()
        split.addWidget(self.results)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([950, 600])
        v.addWidget(split, 1)
        self.setCentralWidget(root)
        # loading wheel over the bracket + results while something slow runs
        self.busy_overlay = BusyOverlay(split)
        self.statusBar().messageChanged.connect(
            lambda m: m and self.busy_overlay.isVisible() and self.busy_overlay.set_message(m))

        m = self.menuBar().addMenu("Help")
        a = QAction("How it works", self); a.triggered.connect(lambda: QMessageBox.information(self, "How it works", HELP))
        m.addAction(a)

        self.mc_timer = QTimer(self); self.mc_timer.setSingleShot(True)   # kept for tests; never started
        self._mc = None            # {"token": int} while a run is in progress
        self.mcp = MCPool()        # simulations run in separate processes (window never freezes)
        self.mc_poll = QTimer(self); self.mc_poll.setInterval(100)
        self.mc_poll.timeout.connect(self._poll_mc)
        QTimer.singleShot(1500, self.mcp.warm_up)
        self._store_key = None     # where this tournament's settings are saved
        self._store_extra = {}

        self.web_status = web_fetch.install(self)
        self._set_busy(True, "Loading VRS standings and auto-calibrating the model…")
        self._job(self.s.load, on_done=self._loaded, on_progress=self._progress_counts)

    # ================================================================ helpers
    def _job(self, fn, *a, on_done=None, on_progress=None, on_error=None, **kw):
        holder = {}

        def done(res):
            self._jobs.discard(holder.get("w"))
            if on_done:
                on_done(res)

        def err(msg):
            self._jobs.discard(holder.get("w"))
            self._set_busy(False)
            short = msg.split("\n")[0]
            self.statusBar().showMessage(short)
            if on_error:
                on_error(short)
            else:
                QMessageBox.warning(self, "Couldn't finish that", short)

        w = workers.start(fn, *a, on_done=done, on_error=err, on_progress=on_progress, **kw)
        holder["w"] = w
        self._jobs.add(w)
        return w

    def _set_busy(self, busy: bool, msg: str = ""):
        self._busy = busy
        for b in (self.btn_teams, self.btn_model, self.tour, self.btn_hltv, self.btn_bt):
            b.setEnabled(not busy)
        self.btn_run.setEnabled(not busy and self._mc is None)
        if busy:
            self._cancel_mc()
            self.busy_overlay.start(msg or "Working…")
        else:
            self.busy_overlay.stop()
        if msg:
            self.statusBar().showMessage(msg)
        if not busy:
            self._update_status()

    def _progress_counts(self, *a):
        if len(a) == 1 and isinstance(a[0], str):
            self.statusBar().showMessage(a[0])
        elif len(a) == 1 and isinstance(a[0], tuple):
            d, t = a[0]
            self.statusBar().showMessage(f"Downloading back-test data {d}/{t}…")

    def _update_status(self):
        s = self.s
        if not s.data:
            return
        cal = s.weights.calib_note or "default weights"
        self.statusBar().showMessage(f"VRS snapshot {s.data.date}  ·  {cal}  ·  {s.hltv_status}")

    # ================================================================ loading
    def _loaded(self, _):
        self.tour.clear()
        for name in PRESETS:
            self.tour.addItem(name, ("preset", name))
        for name in store.list_custom():
            self.tour.addItem(f"Custom · {name}", ("saved_custom", name))
        self.tour.addItem("New custom tournament…", ("custom", None))
        self._set_busy(False)
        last = store.get_last() or {}
        try:
            if last.get("kind") == "event":
                self._open_event(hltv.Event(**last["event"]))
                return
            if last.get("kind") == "saved_custom" and store.load(f"custom:{last['name']}"):
                self._open_saved_custom(last["name"])
                return
            if last.get("kind") == "preset" and last.get("name") in PRESETS:
                self._open_preset(last["name"])
                return
        except Exception:  # noqa: BLE001  (bad saved state -> default)
            pass
        if PRESETS:
            self._open_preset(next(iter(PRESETS)))

    def _after_config(self, keep_picks: bool = False):
        """Teams changed: download histories, then (optionally) HLTV, then refresh."""
        self._cancel_mc()
        self._reset_results()
        self.title.setText(self.s.cfg.name)
        self._set_busy(True, "Downloading match histories…")
        self._job(self.s.load_team_histories, on_done=self._histories_loaded,
                  on_progress=lambda m: self.statusBar().showMessage(m))

    def _histories_loaded(self, _):
        self.s.ref_date = self.s.data.date
        self.s.recompute()
        self._set_busy(False)
        self._rebuild_tabs()
        self.refresh()
        if self.use_hltv.isChecked():
            names = self.s.cfg.all_teams()
            self.statusBar().showMessage("Checking HLTV for results after the VRS snapshot (background)…")
            self._job(self.s.fetch_hltv, names, dict(self.s.cfg.hltv_ids), on_done=self._hltv_done,
                      on_progress=lambda m: self.statusBar().showMessage(m))

    def _hltv_done(self, res):
        payload, status = res
        if self.s is not self.live_s:
            self.live_s.apply_hltv(payload, status)
            return
        if set(payload.get("matches", {}) if payload else {}) - set(self.s.cfg.all_teams()):
            return  # tournament changed meanwhile
        self.s.apply_hltv(payload, status)
        self._update_status()
        self.refresh()

    # ============================================================= tournament
    def _use_live(self):
        """Switch to the live (current VRS) session with a clean slate; saved settings are applied after."""
        self.s = self.live_s
        self.s.weights = Weights.from_dict(self.s.auto_weights.as_dict())
        self.s.manual, self.s.team_temp, self.s.pair_rules_named = {}, {}, []
        self.s.actual = None
        self.btn_actual.setVisible(False)
        self.results.clear_eval()

    # ---- saved settings -------------------------------------------------------
    def _save(self):
        if self._store_key and self.s.cfg.all_teams():
            store.save(self.s, self._store_key, self._store_extra)

    def _restore(self, include_cfg=True) -> bool:
        d = store.load(self._store_key) if self._store_key else None
        if not d:
            return False
        store.apply(self.s, d, include_cfg=include_cfg)
        return True

    def _select_combo(self, kind, val):
        for i in range(self.tour.count()):
            dd = self.tour.itemData(i)
            if dd and dd[0] == kind and (dd[1] == val or (kind == "event" and dd[1].id == val.id)):
                self.tour.blockSignals(True)
                self.tour.setCurrentIndex(i)
                self.tour.blockSignals(False)
                return True
        return False

    def _open_preset(self, name):
        self._use_live()
        self.s.set_preset(name)
        self._store_key, self._store_extra = f"preset:{name}", {}
        restored = self._restore()
        store.set_last({"kind": "preset", "name": name})
        self._select_combo("preset", name)
        self._after_config(keep_picks=restored)

    def _open_saved_custom(self, name):
        self._use_live()
        self._store_key, self._store_extra = f"custom:{name}", {}
        self._restore()
        self.s.last_result = None
        store.set_last({"kind": "saved_custom", "name": name})
        self._select_combo("saved_custom", name)
        self._after_config(keep_picks=True)

    def _tour_chosen(self, i):
        kind, val = self.tour.itemData(i) or (None, None)
        if kind == "preset":
            self._open_preset(val)
        elif kind == "saved_custom":
            self._open_saved_custom(val)
        elif kind == "custom":
            self._use_live()
            self._edit_teams(new=True)
        elif kind == "event":
            self._open_event(val)

    def _browse(self):
        if not self.s.data:
            return
        dlg = BrowseDialog(self._job, self)
        dlg.chosen.connect(self._open_event)
        dlg.backtest_requested.connect(self._open_backtest)
        dlg.exec()

    def _remember_event(self, ev):
        for i in range(self.tour.count()):
            d = self.tour.itemData(i)
            if d and d[0] == "event" and d[1].id == ev.id:
                self.tour.setCurrentIndex(i)
                return
        tag = "past" if ev.past else "HLTV"
        self.tour.addItem(f"{tag} · {ev.name} · {ev.start or '?'}", ("event", ev))
        self.tour.setCurrentIndex(self.tour.count() - 1)

    def _open_event(self, ev):
        import dataclasses as _dc
        self._cancel_mc()
        self._remember_event(ev)
        self._store_key = f"event:{ev.id}"
        self._store_extra = {"event": _dc.asdict(ev)}
        store.set_last({"kind": "event", "event": _dc.asdict(ev)})
        if not ev.past and store.load(self._store_key):
            self._use_live()
            self._restore()
            self.s.last_result = None
            self._after_config(keep_picks=True)
            return
        if ev.past:
            self._set_busy(True, f"Loading {ev.name} (teams, results, VRS snapshot before it)…")
            self._job(evaluate.prepare_past_session, Session, self.live_s.auto_weights, ev,
                      on_done=self._past_loaded, on_progress=lambda m: self.statusBar().showMessage(str(m)))
        else:
            self._use_live()
            self._set_busy(True, f"Reading teams for {ev.name} from HLTV…")

            def done(teams, ev=ev):
                self._set_busy(False)
                self._hltv_event_loaded(ev, teams)

            self._job(hltv.event_teams, ev, on_done=done)

    def _past_loaded(self, ps):
        ps.hltv_status = f"past event, rated with the VRS snapshot of {ps.data.date}"
        self.s = ps
        if self._restore():          # your saved edits (format, seeds, weights, picks...) win
            ps.recompute()
        self.title.setText(f"{ps.cfg.name} (past)")
        self.btn_actual.setVisible(True)
        self._reset_results()
        self._set_busy(False)
        self._rebuild_tabs()
        self.refresh()
        msg = []
        if not ps.format_known:
            msg.append("I couldn't recognize this event's format from its results, so the bracket uses a guess. "
                       "Match-by-match accuracy still works; pick the real format in Format & teams for placements.")
        if ps.actual and ps.actual.unmatched:
            msg.append("Not in VRS (rated at the bottom): " + ", ".join(ps.actual.unmatched))
        if msg:
            QMessageBox.information(self, ps.cfg.name, "\n\n".join(msg))

    def _fill_actual(self):
        n = self.s.fill_actual()
        self.refresh()
        self._save()
        self.statusBar().showMessage(
            f"Filled {n} real results. Picks stop where the real pairings differ from this format/seeding.", 8000)

    def _open_backtest(self, events):
        dlg = BacktestDialog(self._job, self._start_backtest, events, self)
        dlg.setModal(False)
        dlg.show()
        self._bt_dialog = dlg

    def _start_backtest(self, events_fn, sims, on_progress, on_done):
        weights = Weights.from_dict(self.s.weights.as_dict())

        def job(progress=None):
            progress("Finding events on HLTV…")
            evs = events_fn()
            if not evs:
                raise RuntimeError("No past events matched those filters.")
            return evaluate.backtest(Session, weights, evs, n_sims=sims, progress=progress,
                                     runner=lambda a: self.mcp.run_blocking(a, a.pop("n_sims")))

        self._job(job, on_done=on_done, on_progress=on_progress,
                  on_error=lambda m: on_progress(f"Stopped: {m}"))

    def _hltv_event_loaded(self, ev, teams):
        if not teams:
            QMessageBox.information(self, "No teams yet", "HLTV hasn't listed the teams for this event yet.")
            return
        mapping = hltv.match_to_vrs([n for n, _ in teams], self.s.team_names())
        found = [mapping[n] for n, _ in teams if mapping.get(n)]
        ids = {mapping[n]: tid for n, tid in teams if mapping.get(n) and tid}
        missing = [n for n, _ in teams if not mapping.get(n)]
        n = len(found)
        fmt = ("Valve Major (32 teams)" if n == 32 else "Swiss + playoffs" if n == 16
               else "GSL groups + playoffs" if n in (4, 8) else "Round robin")
        cfg = TournamentConfig(name=ev.name, fmt=fmt, teams=self.s._seed_sort(found), hltv_ids=ids)
        if missing:
            QMessageBox.information(self, "Some teams not in VRS",
                                    "Couldn't match: " + ", ".join(missing) + ". Add them by hand if needed.")
        self._edit_teams(cfg=cfg)

    def _edit_teams(self, new=False, cfg=None):
        if not self.s.data:
            return
        base = cfg or (TournamentConfig(name="Custom") if new else None)
        dlg = TeamsDialog(self.s, base, self)
        if dlg.exec():
            cfg = dlg.result_config()
            if new:
                self._store_key, self._store_extra = f"custom:{cfg.name}", {}
                store.set_last({"kind": "saved_custom", "name": cfg.name})
                if not self._select_combo("saved_custom", cfg.name):
                    self.tour.insertItem(self.tour.count() - 1, f"Custom · {cfg.name}", ("saved_custom", cfg.name))
                    self._select_combo("saved_custom", cfg.name)
            self.s.set_config(cfg)
            self._save()
            self._after_config()

    def _edit_model(self):
        dlg = ModelDialog(self.s, self, on_recalibrate=self._recalibrate, run_job=self._job)
        if dlg.exec():
            self._save()
            self._mark_outdated()
            self.refresh()
            if dlg.wants_optimize:
                QTimer.singleShot(0, self._open_optimize)

    def _open_optimize(self):
        """Optimize window: a normal window (doesn't block the app), like Backtest."""
        from .optimize_dialog import OptimizeDialog
        if getattr(self, "_opt_dialog", None) is not None and self._opt_dialog.isVisible():
            self._opt_dialog.raise_(); self._opt_dialog.activateWindow()
            return
        dlg = OptimizeDialog(self._job, Weights.from_dict(self.s.weights.as_dict()), self)
        dlg.setModal(False)
        dlg.applied.connect(self._apply_optimized)
        dlg.show()
        self._opt_dialog = dlg

    def _apply_optimized(self, values: dict):
        for k, v in values.items():
            if hasattr(self.s.weights, k):
                setattr(self.s.weights, k, v)
        if store.load_defaults():          # saved as defaults for every tournament
            for sess in {id(self.s): self.s, id(self.live_s): self.live_s}.values():
                sess.auto_weights = store.with_defaults(sess.auto_weights)
        self.s.recompute()
        self._save()
        self._mark_outdated()
        self.refresh()
        self._update_status()
        self.statusBar().showMessage("Optimized parameters applied. Press Run Monte Carlo to see the new odds.", 8000)

    def _recalibrate(self):
        self._set_busy(True, "Re-running auto calibration…")

        def job(progress=None):
            return auto_weights(progress=lambda d, t: progress((d, t)), use_cache=False)

        def done(w):
            w = store.with_defaults(w)
            self.s.auto_weights = w
            keep = {k: getattr(self.s.weights, k) for k in
                    ("temp_global", "temp_bo1", "temp_bo3", "temp_bo5", "temp_playoffs", "noise_sd")}
            self.s.weights = Weights.from_dict({**w.as_dict(), **keep})
            self.s.recompute()
            self._set_busy(False)
            self.refresh()

        self._job(job, on_done=done, on_progress=self._progress_counts)

    # ================================================================ bracket
    def _rebuild_tabs(self):
        self.tabs.blockSignals(True)
        self.tabs.clear()
        self.views = {}
        for st in self.s.stages():
            sv = StageView(st)
            sv.picked.connect(self._picked)
            self.views[st] = sv
            self.tabs.addTab(sv, st)
        self.tabs.blockSignals(False)
        self._last_pending = None

    def refresh(self, schedule_mc: bool = True):
        if not self.s.breakdown:
            return
        matches, done, final, records = self.s.walk()
        self._walk = (matches, records)
        self._dirty = set(self.views)
        cur = self.tabs.currentWidget()
        pending = next((m["stage"] for m in matches if m["winner"] is None), None)
        if pending and pending != self._last_pending and pending in self.views:
            cur = self.views[pending]          # about to switch there; draw that one
        for st, view in self.views.items():
            if view is cur:
                self._render_stage(st)
        self._after_render(matches, done, final, schedule_mc)

    def _render_stage(self, st):
        """Draw one stage tab (only the visible one is redrawn on each click)."""
        if st not in self._dirty or not hasattr(self, "_walk"):
            return
        self._dirty.discard(st)
        matches, records = self._walk
        cfg = self.s.cfg
        group_of = self.s.gsl_group_of()
        for _st, view in ((st, self.views[st]),):
            kind = stage_kind(cfg.fmt, st)
            sm = [m for m in matches if m["stage"] == st]
            if kind == "elim":
                n = 8 if cfg.fmt.startswith("Valve Major") else (
                    len(cfg.teams) if st == "Bracket" else len(cfg.teams) // 2)
            elif kind == "swiss":
                n = 16 if cfg.fmt.startswith("Valve Major") else len(cfg.teams)
            else:
                n = len(cfg.teams)
            recs = {t: r for (s_, t), r in records.items() if s_ == st}
            scroll = (view.horizontalScrollBar().value(), view.verticalScrollBar().value())
            view.render(sm, kind, total_rounds(kind, n, cfg.wins), recs, cfg.wins, group_of,
                        n_teams=n, bo_mode=cfg.bo_mode if not cfg.fmt.startswith("Valve Major") else "valve")
            view.horizontalScrollBar().setValue(scroll[0]); view.verticalScrollBar().setValue(scroll[1])

    def _after_render(self, matches, done, final, schedule_mc):
        pending = next((m["stage"] for m in matches if m["winner"] is None), None)
        if pending and pending != self._last_pending and pending in self.views:
            self.tabs.setCurrentWidget(self.views[pending])
        self._last_pending = pending
        n_picks = len(self.s.picks)
        if done and final:
            champ = min(final.items(), key=lambda kv: place_bounds(kv[1]))[0]
            self.pick_lbl.setText(f"{n_picks} picks · bracket complete · your champion: {champ}")
        else:
            self.pick_lbl.setText(f"{n_picks} picks · now picking: {pending}")
        if schedule_mc:
            self._mark_outdated()

    def _picked(self, key, winner):
        self.s.pick(key, winner)
        self.refresh()
        self._save()

    def _fill(self, mode):
        self.s.fill_pending(mode)
        self.refresh()
        self._save()

    def _fill_all(self):
        self.s.fill_all("rand")
        self.refresh()
        self._save()

    def _fill_expected(self):
        """Fill the rest of the current stage following the Monte Carlo's expected placings."""
        n, stage, used = self.s.fill_stage_expected()
        self.refresh()
        self._save()
        if not n:
            self.statusBar().showMessage("Nothing left to pick.", 5000)
        elif used:
            self.statusBar().showMessage(
                f"{stage}: {n} matches filled from the last Monte Carlo's expected results. "
                "The next stage is yours to pick.", 8000)
        else:
            self.statusBar().showMessage(
                f"{stage}: no Monte Carlo results yet, so favorites won. Press Run Monte Carlo first "
                "to follow the expected placings.", 10000)

    def _undo(self):
        self.s.undo_round()
        self.refresh()
        self._save()

    def _clear(self):
        self.s.picks.clear()
        self.refresh()
        self._save()

    # ---- saved pick sets ---------------------------------------------------------
    def _build_picks_menu(self):
        import datetime as _dt
        m = self.picks_menu
        m.clear()
        key = self._store_key
        if not key:
            a = m.addAction("Pick a tournament first"); a.setEnabled(False)
            return
        m.addAction("Save picks as…", self._save_pick_set)
        sets = store.list_pick_sets(key)
        if sets:
            m.addSeparator()
            lab = m.addAction("Load:"); lab.setEnabled(False)
            for name, d in sets.items():
                when = _dt.datetime.fromtimestamp(d.get("saved", 0)).strftime("%b %d %H:%M")
                m.addAction(f"{name}   ({len(d['picks'])} picks, {when})",
                            lambda n=name: self._load_pick_set(n))
            dm = m.addMenu("Delete")
            for name in sets:
                dm.addAction(name, lambda n=name: self._delete_pick_set(n))
        m.addSeparator()
        m.addAction("Export picks to file…", self._export_picks)
        m.addAction("Import picks from file…", self._import_picks)

    def _save_pick_set(self):
        import datetime as _dt
        if not self.s.picks:
            self.statusBar().showMessage("No picks to save yet.", 5000)
            return
        default = _dt.datetime.now().strftime("Picks %b %d %H:%M")
        name, ok = QInputDialog.getText(self, "Save picks", "Name for these picks:", text=default)
        name = name.strip()
        if not ok or not name:
            return
        if name in store.list_pick_sets(self._store_key) and QMessageBox.question(
                self, "Save picks", f"Replace the saved picks called \"{name}\"?") != QMessageBox.Yes:
            return
        store.save_pick_set(self._store_key, name, self.s.picks)
        self.statusBar().showMessage(f"Saved {len(self.s.picks)} picks as \"{name}\".", 6000)

    def _apply_picks(self, picks: dict, label: str):
        self.s.picks = dict(picks)
        self.refresh()                     # drops picks that don't fit this bracket
        self._save()
        kept = len(self.s.picks)
        msg = f"Loaded {kept} picks from {label}."
        if kept < len(picks):
            msg += f" {len(picks) - kept} didn't match the current bracket and were dropped."
        self.statusBar().showMessage(msg, 8000)

    def _load_pick_set(self, name):
        d = store.list_pick_sets(self._store_key).get(name)
        if d:
            self._apply_picks(store.picks_from_list(d["picks"]), f"\"{name}\"")

    def _delete_pick_set(self, name):
        if QMessageBox.question(self, "Delete picks", f"Delete the saved picks \"{name}\"? "
                                "This can't be undone.") == QMessageBox.Yes:
            store.delete_pick_set(self._store_key, name)

    def _export_picks(self):
        import json, re
        if not self.s.picks:
            self.statusBar().showMessage("No picks to export yet.", 5000)
            return
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", self.s.cfg.name or "picks")
        path, _ = QFileDialog.getSaveFileName(self, "Export picks", f"{base}_picks.json", "Picks (*.json)")
        if not path:
            return
        try:
            with open(path, "w") as f:
                json.dump({"tournament": self.s.cfg.name, "picks": store.picks_to_list(self.s.picks)}, f, indent=1)
            self.statusBar().showMessage(f"Exported {len(self.s.picks)} picks.", 6000)
        except OSError as e:
            QMessageBox.warning(self, "Export picks", f"Couldn't write the file: {e}")

    def _import_picks(self):
        import json
        path, _ = QFileDialog.getOpenFileName(self, "Import picks", "", "Picks (*.json)")
        if not path:
            return
        try:
            with open(path) as f:
                d = json.load(f)
            picks = store.picks_from_list(d["picks"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            QMessageBox.warning(self, "Import picks", f"That doesn't look like a picks file: {e}")
            return
        if d.get("tournament") and d["tournament"] != self.s.cfg.name and QMessageBox.question(
                self, "Import picks", f"These picks are from \"{d['tournament']}\". Load them anyway?"
        ) != QMessageBox.Yes:
            return
        self._apply_picks(picks, "the file")

    def _tab_changed(self, i):
        w = self.tabs.widget(i)
        if isinstance(w, StageView):
            self._render_stage(w.stage)
            self.results.show_stage(w.stage)

    # ================================================================ Monte Carlo
    def _schedule_mc(self):
        """Sims only run when you press Run; edits just mark the last result as outdated."""
        self._mark_outdated()

    def _mark_outdated(self):
        if self._mc is None and self.s.last_result is not None:
            self.prog.setValue(100)
            self.prog.setFormat("Outdated")
            self.prog.setToolTip("Picks or settings changed since the last run. Press Run Monte Carlo to update.")

    def _reset_results(self):
        self.results.clear_eval()
        if self._mc is None:
            self.prog.setValue(0)
            self.prog.setFormat("Not run yet")

    def _mc_buttons(self, running: bool):
        self.btn_run.setEnabled(not running and not self._busy)
        self.btn_pause.setEnabled(running)
        self.btn_stop.setEnabled(running)
        self.btn_pause.setText("Pause")

    def _toggle_pause(self):
        if not self._mc:
            return
        if self.mcp.paused:
            self.mcp.resume()
            self.btn_pause.setText("Pause")
            self.prog.setFormat("%p%")
        else:
            self.mcp.pause()
            self.btn_pause.setText("Resume")
            self.prog.setFormat("Paused · %p%")

    def _cancel_mc(self):
        if self._mc:
            self.mcp.stop()                # workers stop within ~100 simulations
            self._mc["stopping"] = True
            self.btn_pause.setEnabled(False)
            self.btn_stop.setEnabled(False)
            self.prog.setFormat("Stopping…")

    def _run_mc(self, n: int, live: bool = False):
        if self._busy or not self.s.breakdown or self._mc is not None or self.mcp.run is not None:
            return                         # already running: ignore the extra click
        ok, msg = self.s.cfg.valid()
        if not ok:
            self.statusBar().showMessage(msg)
            return
        self._mc_token += 1
        args = self.s.mc_args(n, self.lock.isChecked())
        args.pop("n_sims", None)
        try:
            self.mcp.start(args, n)
        except Exception as e:  # noqa: BLE001
            self.statusBar().showMessage(f"Couldn't start the simulation: {e}")
            return
        self._mc = {"token": self._mc_token, "session": self.s, "stopping": False}
        self._mc_buttons(True)
        self.prog.setRange(0, 100)
        self.prog.setValue(0)
        self.prog.setFormat("%p%")
        self.statusBar().showMessage(f"Simulating {n:,} tournaments on {self.mcp.n} CPU cores…")
        self.mc_poll.start()

    def _poll_mc(self):
        if not self._mc:
            self.mc_poll.stop()
            return
        if not self._mc["stopping"]:
            self.prog.setValue(int(self.mcp.fraction() * 100))
        out = self.mcp.poll()
        if out is None:
            return
        self.mc_poll.stop()
        run, self._mc = self._mc, None
        self._mc_buttons(False)
        kind, payload = out
        if kind == "stopped" or run["stopping"]:
            self.prog.setFormat("Stopped")
            return
        if kind == "error":
            self.prog.setFormat("Failed")
            self.statusBar().showMessage(f"Simulation failed: {payload}")
            return
        res = payload
        if run["session"] is not self.s:
            return                         # tournament changed while it ran
        self.s.last_result = res
        self.prog.setValue(100)
        self.prog.setFormat("Complete")
        try:
            self.results.set_result(res, self.s)
            cur = self.tabs.currentWidget()
            if isinstance(cur, StageView):
                self.results.show_stage(cur.stage)
            if self.s.actual is not None:
                self._evaluate(res)
        except Exception as e:  # noqa: BLE001
            self.statusBar().showMessage(f"Couldn't show the results: {e}")
            return
        self.statusBar().showMessage(
            f"{res.n_sims:,} simulations in {res.seconds:.1f}s"
            + (f" · {len(self.s.picks)} picks locked" if self.lock.isChecked() and self.s.picks else ""), 6000)

    def shutdown(self):
        """Called when the app closes: stop the worker processes."""
        self.mc_poll.stop()
        self.mcp.shutdown()

    def _evaluate(self, res):
        """Accuracy is always judged on a run WITHOUT picks (the real pre-event prediction)."""
        s = self.s
        if self.lock.isChecked() and s.picks:
            args = s.mc_args(max(2000, res.n_sims), lock_picks=False)
            n = args.pop("n_sims")

            def job(progress=None):
                return self.mcp.run_blocking(args, n)

            self._job(job, on_done=lambda r, s=s: s is self.s and self.results.set_eval(evaluate.evaluate(s, r, s.actual)))
        else:
            self.results.set_eval(evaluate.evaluate(s, res, s.actual))
