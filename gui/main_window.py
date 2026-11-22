"""Main window: tournament picker, clickable bracket, live Monte Carlo odds."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton,
    QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from core import hltv
from core.presets import PRESETS
from core.session import Session, TournamentConfig, FORMATS
from core.tournaments import run_monte_carlo, place_bounds
from core.calibrate import auto_weights
from core.model import Weights

from . import workers
from .bracket import StageView, stage_kind, total_rounds
from .dialogs import TeamsDialog, ModelDialog
from .results import ResultsPanel
from .browse import BrowseDialog, BacktestDialog
from . import web_fetch
from core import evaluate

LIVE_SIMS = 2000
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
                        ("Undo round", self._undo),
                        ("Clear picks", self._clear)):
            b = QPushButton(txt); b.clicked.connect(fn); r2.addWidget(b)
        self.btn_actual = QPushButton("Actual results")
        self.btn_actual.setToolTip("Fill the bracket with what really happened")
        self.btn_actual.clicked.connect(self._fill_actual)
        self.btn_actual.setVisible(False)
        r2.addWidget(self.btn_actual)
        self.pick_lbl = QLabel(""); self.pick_lbl.setObjectName("muted")
        r2.addWidget(self.pick_lbl)
        r2.addStretch(1)
        self.live = QCheckBox("Live odds"); self.live.setChecked(True)
        self.live.setToolTip(f"Re-run {LIVE_SIMS:,} simulations after every pick")
        r2.addWidget(self.live)
        self.lock = QCheckBox("Lock my picks"); self.lock.setChecked(True)
        self.lock.toggled.connect(lambda _: self._schedule_mc())
        r2.addWidget(self.lock)
        self.sims = QComboBox(); self.sims.addItems(["5,000", "10,000", "25,000", "50,000", "100,000"])
        self.sims.setCurrentIndex(1)
        r2.addWidget(self.sims)
        self.btn_run = QPushButton("Run Monte Carlo"); self.btn_run.setObjectName("primary")
        self.btn_run.clicked.connect(lambda: self._run_mc(int(self.sims.currentText().replace(",", ""))))
        r2.addWidget(self.btn_run)
        self.prog = QProgressBar(); self.prog.setMaximumWidth(180); self.prog.setRange(0, 100)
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

        m = self.menuBar().addMenu("Help")
        a = QAction("How it works", self); a.triggered.connect(lambda: QMessageBox.information(self, "How it works", HELP))
        m.addAction(a)

        self.mc_timer = QTimer(self); self.mc_timer.setSingleShot(True)
        self.mc_timer.timeout.connect(lambda: self._run_mc(LIVE_SIMS, live=True))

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
        for b in (self.btn_teams, self.btn_model, self.btn_run, self.tour):
            b.setEnabled(not busy)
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
        self.tour.addItem("Custom…", ("custom", None))
        self._set_busy(False)
        if PRESETS:
            self.s.set_preset(next(iter(PRESETS)))
            self._after_config()

    def _after_config(self):
        """Teams changed: download histories, then (optionally) HLTV, then refresh."""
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
        if self.s is not self.live_s:
            self.live_s.weights = Weights.from_dict(self.s.weights.as_dict())
            self.live_s.pair_rules_named = list(self.s.pair_rules_named)
            self.s = self.live_s
        self.btn_actual.setVisible(False)
        self.results.clear_eval()

    def _tour_chosen(self, i):
        kind, val = self.tour.itemData(i) or (None, None)
        if kind == "preset":
            self._use_live()
            self.s.set_preset(val)
            self._after_config()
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
        self._remember_event(ev)
        if ev.past:
            self._set_busy(True, f"Loading {ev.name} (teams, results, VRS snapshot before it)…")
            self._job(evaluate.prepare_past_session, Session, self.s.weights, ev,
                      on_done=self._past_loaded, on_progress=lambda m: self.statusBar().showMessage(str(m)))
        else:
            self._use_live()
            self.statusBar().showMessage(f"Reading teams for {ev.name}…")
            self._job(hltv.event_teams, ev, on_done=lambda teams, ev=ev: self._hltv_event_loaded(ev, teams))

    def _past_loaded(self, ps):
        ps.pair_rules_named = list(self.s.pair_rules_named)
        ps.hltv_status = f"past event, rated with the VRS snapshot of {ps.data.date}"
        self.s = ps
        self.title.setText(f"{ps.cfg.name} (past)")
        self.btn_actual.setVisible(True)
        self.results.clear_eval()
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
            return evaluate.backtest(Session, weights, evs, n_sims=sims, progress=progress)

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
            self.s.set_config(dlg.result_config())
            self._after_config()

    def _edit_model(self):
        dlg = ModelDialog(self.s, self, on_recalibrate=self._recalibrate)
        if dlg.exec():
            self.refresh()

    def _recalibrate(self):
        self._set_busy(True, "Re-running auto calibration…")

        def job(progress=None):
            return auto_weights(progress=lambda d, t: progress((d, t)), use_cache=False)

        def done(w):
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
        cfg = self.s.cfg
        group_of = self.s.gsl_group_of()
        for st, view in self.views.items():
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
            self._schedule_mc()

    def _picked(self, key, winner):
        self.s.pick(key, winner)
        self.refresh()

    def _fill(self, mode):
        self.s.fill_pending(mode)
        self.refresh()

    def _fill_all(self):
        self.s.fill_all("rand")
        self.refresh()

    def _undo(self):
        self.s.undo_round()
        self.refresh()

    def _clear(self):
        self.s.picks.clear()
        self.refresh()

    def _tab_changed(self, i):
        w = self.tabs.widget(i)
        if isinstance(w, StageView):
            self.results.show_stage(w.stage)

    # ================================================================ Monte Carlo
    def _schedule_mc(self):
        if self.live.isChecked() and not self._busy and self.s.breakdown:
            self.mc_timer.start(250)

    def _run_mc(self, n: int, live: bool = False):
        if self._busy or not self.s.breakdown:
            return
        ok, msg = self.s.cfg.valid()
        if not ok:
            self.statusBar().showMessage(msg)
            return
        self._mc_token += 1
        token = self._mc_token
        args = self.s.mc_args(n, self.lock.isChecked())
        self.prog.setValue(0)

        def job(progress=None):
            return run_monte_carlo(**args, progress=lambda x: progress(int(x * 100)))

        def done(res, token=token):
            if token != self._mc_token:
                return
            self.s.last_result = res
            self.prog.setValue(100)
            self.results.set_result(res, self.s)
            cur = self.tabs.currentWidget()
            if isinstance(cur, StageView):
                self.results.show_stage(cur.stage)
            if self.s.actual is not None:
                self._evaluate(res)
            self.statusBar().showMessage(
                f"{res.n_sims:,} simulations in {res.seconds:.1f}s"
                + (f" · {len(self.s.picks)} picks locked" if self.lock.isChecked() and self.s.picks else ""), 6000)

        self._job(job, on_done=done, on_progress=lambda p, token=token:
                  self.prog.setValue(p) if token == self._mc_token else None)

    def _evaluate(self, res):
        """Accuracy is always judged on a run WITHOUT picks (the real pre-event prediction)."""
        s = self.s
        if self.lock.isChecked() and s.picks:
            args = s.mc_args(max(2000, res.n_sims), lock_picks=False)

            def job(progress=None):
                return run_monte_carlo(**args)

            self._job(job, on_done=lambda r, s=s: s is self.s and self.results.set_eval(evaluate.evaluate(s, r, s.actual)))
        else:
            self.results.set_eval(evaluate.evaluate(s, res, s.actual))
