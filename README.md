# CS2 Tournament Simulator (Qt desktop app)

HLTV-style bracket you can click through, with a Monte Carlo engine behind it that gives every team's odds of every outcome (3-0, 3-1 ... 0-3, advancing, each playoff round, each final placing). Your picks stay locked while it simulates the rest.

## Run

NixOS:
```
cd cs2sim-app
nix-shell
python main.py
```
If the window doesn't show up on Wayland, try `QT_QPA_PLATFORM=xcb python main.py`.

Anything else:
```
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

The first launch downloads the VRS data and back-tests the model (about 10-60 s). Everything is cached in `~/.cache/cs2sim/`.

## Using it

1. **Tournament box**: pick a preset (PGL Major Singapore 2026 is built in) or **Custom…**. Click **Tournaments…** to browse upcoming events and search past ones on HLTV.
2. **Bracket tabs** (one per stage): click a team to make it win, click again to clear. The next round's pairings appear once a round is fully picked, using the real rules. Orange border = not picked yet.
3. **Favorites win round / Random round / Random rest / Undo round / Clear picks** fill or reset picks quickly.
4. **Run Monte Carlo** fills the right panel. Simulations only run when you press it; after you change picks or settings the progress bar says *Outdated*. **Pause/Resume** and **Stop** work while it runs, and the bar says *Complete* when it's done. Simulations run in separate worker processes (one per CPU core, minus one), so the window stays responsive and runs use all your cores.
   - *Stage odds*: per-stage probabilities plus the expected Swiss table
   - *Placements*: expected outcome (most likely finishing order) and the chance of every place
   - *Team*: everything for one team, plus its auto parameters. Double-click a team in any table to jump here.
5. **Format & teams…**: change format, add/remove teams, reorder seeds (default is VRS order, Valve's rule).
6. **Model & chaos…**: see every team's auto parameters, add manual adjustments, override weights, set temperatures, add matchup rules ("A always beats B" or a custom temperature for one matchup).

## Optimize the parameters on past events

**Model & chaos… → Weights → Optimize with backtests…** loads the last X past events from HLTV (filter by type and prize) and tunes the weights, map scale and temperatures so the model gives the real winners the highest possible chances. It learns from the older ~70% of events and is scored on the newest ~30% it never saw, so you can see if it really helps before clicking **Apply**. With "make these the defaults" checked, the values become the starting point for every tournament (saved in `~/.config/cs2sim/default_weights.json`; *Forget optimized defaults* removes them). Use 20+ events for stable results; the per-tournament uncertainty isn't tuned, because single matches can't measure it.

Scores are match scores: 100 × (1 − Brier / 0.25), where Brier is the average of (1 − chance given to the real winner)². 0 = coin flip, 100 = perfect.

## Troubleshooting

Errors, failed HLTV requests and HLTV check prompts are written to `~/.cache/cs2sim/app.log`. If something misbehaves, that file says what happened.

## Saved settings

Everything you change for a tournament is saved automatically in `~/.config/cs2sim/tournaments/`:
format and teams, seed order, manual adjustments, team temperatures, matchup rules, the weights and chaos values you changed, and your picks. The app also reopens the last tournament you had open. Weights you never touched keep following the automatic calibration. To start a tournament fresh, delete its file in that folder.

## Past tournaments and accuracy

- **Tournaments… → Past**: search HLTV's archive by date, type and prize. Opening a past event rates every team with the VRS snapshot from *before* the event started, so the prediction can't peek at the results.
- **Actual results** (button next to the picks buttons): fills the bracket with what really happened, as far as the real pairings match the format.
- **Accuracy tab** (right panel, after a Monte Carlo run): predicted vs real final placings, the chance the model gave every real winner, and the scores below. It always uses a run without your picks, so it judges the real pre-event prediction.
- **Backtest…**: runs the last X past events (or the events from your archive search) and scores the model overall. It's compared against "VRS points only" so you can see if the extra factors help. Export to CSV.

Scores:
- **Match score** = 100 × (1 − Brier / 0.25). 0 = coin flip, 100 = perfect. Brier is the average of (1 − chance given to the real winner)².
- **Placement score** = 100 × rank correlation between predicted and real final placings.
- **Quality score** = average of the two.
- Also shown: % of matches the favorite won, log-loss, champion odds and their rank.

The format of a past event is guessed from how many teams and matches it had (Swiss, GSL, bracket, round robin). If it can't tell, match-level accuracy still works and you can set the format in **Format & teams…**. Recent events overlap the months the weights were fitted on, so they're partly in-sample.

## HLTV and Cloudflare

HLTV blocks normal HTTP clients (that was the 403). The app now loads HLTV pages in a hidden built-in Chromium (Qt WebEngine), like your normal browser. If Cloudflare asks for a click, a small window pops up; do it once and the cookie is kept in `~/.cache/cs2sim/web`. Pages of finished events are cached for 30 days, everything else for 6 hours.

## Where the parameters come from (no manual input needed)

- **Valve Regional Standings** (official GitHub, data from HLTV): VRS points, last 6 months of matches, events each team cashed at.
- **HLTV** (optional, best effort): upcoming events, their team lists, and results played after the latest VRS snapshot. It sits behind Cloudflare, so it can fail; the app falls back to VRS data and says so in the status bar.
- **Auto-calibration**: the app takes the last few monthly VRS snapshots, computes every top-60 team's features as of one month, and checks them against the results of the next month. All weights and the scale are fitted to those results (maximum likelihood with a mild pull toward sensible defaults). The fit and how it compares to plain VRS points are shown in the status bar and the Model dialog.

Per team, computed automatically:
- VRS points
- last 3 months win rate
- win rate vs the top 20
- results vs what VRS expected
- days idle (cold)
- matches in the last 14 days (fatigue)
- **playoff dropoff**

**Playoff dropoff**: compares how a team does in the last 3 days of events it cashed at (where playoffs happen) vs the rest of its matches, both measured against VRS expectation. Small samples are shrunk toward 0. It's added to the team's rating only in playoff stages. Its weight is fitted in the back-test too.

## The math

```
rating = VRS points + form + vs top 20 + vs expectation - cold - fatigue + manual
playoff rating = rating + playoff dropoff

map win % = 1 / (1 + 10^((rating B - rating A) / (scale x temperature)))
Bo1 = p,  Bo3 = p^2 (3 - 2p),  Bo5 = p^3 (10 - 15p + 6p^2)
temperature = tournament x Bo (Bo1 1.25, Bo3 1.0, Bo5 0.9) x playoff stage x matchup rule
```
Each simulated tournament also shifts every team's rating by a random amount (uncertainty), so "hot" and "cold" tournaments happen.

## Formats

| Format | Rules |
|---|---|
| Valve Major (32) | Stage 1 → Stage 2 (+8 invites) → Stage 3 (+8 invites) → 8-team single elim |
| Swiss + playoffs | Valve rules by default (1v9 opener, Buchholz, priority table, Bo3 for advance/elim), or all Bo1/Bo3, or seed-only pairing |
| GSL groups + playoffs | Snake-seeded groups of 4, winners seeded above runners-up |
| Single elimination | 1v8, 4v5 / 2v7, 3v6 bracket |
| Round robin | Everyone plays everyone |

## Files

```
main.py               start here
gui/                  Qt windows (bracket, results panel, dialogs, theme)
core/session.py       glue between the GUI and the engine
core/data_vrs.py      VRS download + parsing + team features
core/hltv.py          HLTV scraping (events, teams, recent results)
core/calibrate.py     back-test + auto weights
core/model.py         rating equation
core/formats.py       Swiss / GSL / bracket / round robin engines
core/tournaments.py   events, Monte Carlo, manual pick replay
core/presets.py       built-in tournaments
```
