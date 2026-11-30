# FPL Analytics Dashboard

A daily data pipeline and interactive dashboard for Fantasy Premier League —
pulls live data from the official FPL API, cleans and analyzes it with
Python/pandas, and publishes an interactive squad tracker + value-pick
explorer. Runs itself on a schedule via GitHub Actions.

**Live dashboard:** _add your GitHub Pages URL here after the first deploy
(Settings → Pages, once the `update_data` workflow has run once)._

![Dashboard — light mode](docs/screenshot-light.png)
<details>
<summary>Dark mode</summary>

![Dashboard — dark mode](docs/screenshot-dark.png)
</details>

## What it does

- **Squad tracker** — points and overall-rank trend across the season,
  bench points left on the table each gameweek, transfer-hit cost, current
  XI + bench with the captain flagged.
- **Value-pick analytics** — a blended points-per-£m / form-per-£m score,
  filterable by position, plus a differentials table (low-ownership players
  still producing) and an injury-watch list.
- **Rival tracker**: me against everyone in my mini-league. The league
  table with the gap to me, each manager's league rank gameweek by gameweek,
  a head to head with any rival (players only I own, players only they own,
  captaincy differences and what they were worth this gameweek), my league
  differentials, and the league's template players I don't own.
- **Captain picker** — ranks my squad for the next gameweek by expected
  points (season points per game, xG/xA, recent form, minutes, fixture
  difficulty, injury flags) with a one-line reason per player, and backtests
  the picker against the captains I actually chose. Also exported for Power BI
  as `data/powerbi/fact_captain_pick.csv` and `fact_captain_backtest.csv`.
  Refresh it from the saved CSVs without the API: `python -m fpl_analytics.captain`.
- **Starting XI decider**: picks the legal XI (1 GK, 3-5 DEF, 2-5 MID,
  1-3 FWD) with the most expected points from my 15 for the next gameweek,
  orders the bench so the most useful sub comes on first, and explains each
  close call (under 1 expected point apart). The backtest replays every past
  gameweek with only the data known before its deadline, runs both line-ups
  (mine and the decider's) through FPL's automatic substitution rules with the
  real minutes, and compares the bench points left. Power BI:
  `fact_lineup_pick.csv` and `fact_lineup_backtest.csv`. Refresh offline with
  `python -m fpl_analytics.lineup`.
- **Transfer suggester**: samples 400 managers spread across the top 10,000
  of the Overall league each day and shows what they bought and sold at the
  last deadline, their ownership and effective ownership (EO) next to
  everyone's, the top-10k players I don't own, and my exposure to each of my
  players. Then it ranks single transfers (same position, in budget, max 3
  per club) by how much they add to my best XI over the next 3 gameweeks,
  turns that into roughly how many places it's worth at my rank, and shows the
  rank risk each one covers or adds if a player hauls. A second list follows
  the top 10k's most-bought players. Power BI: `fact_top10k_ownership.csv`
  (one row per player per gameweek, history kept) and
  `fact_transfer_suggestion.csv`.
- **Top 10k planner**: a model of the next deadline. Each sampled top-10k
  manager's likely transfers (from their free transfers, bank and expected
  points), best XI and captain give projected effective ownership (xEO), so
  the dashboard shows my exposure to each player, the biggest threats to my
  rank and my expected edge on the top 10k. Also: top-10k ownership gameweek
  to gameweek, everyone's transfers day by day, fixture swings, and how many
  of the top 10k still have each chip.
- Refreshes itself automatically: a scheduled GitHub Action re-runs the
  pipeline, commits the new data, and redeploys the dashboard — no manual
  step required once it's set up.

## Workflow

```
Datenabruf          Bereinigung         Analyse              Visualisierung       Publikation
(fetch.py)    ->    (clean.py)    ->    (metrics.py,   ->    (dashboard/     ->   (GitHub Pages,
official FPL         raw JSON ->         squad.py)            index.html,          GitHub Actions,
API, no auth          tidy pandas        value scores,         inline SVG           daily cron)
needed                 DataFrames         rank trend,           charts, no
                                           bench waste           chart library)
```

Each stage is its own module so it can be tested and reused independently:

```
src/fpl_analytics/
├── fetch.py      # HTTP calls to the official FPL API (bootstrap-static,
│                 #   fixtures, entry history, entry picks, transfers)
├── clean.py      # raw JSON -> tidy pandas DataFrames
├── metrics.py    # value-pick scoring, differentials, injury watch
├── squad.py      # season summary, rank trend, bench-waste tracking
├── rivals.py     # mini-league rival tracker (standings, rank trend,
│                 #   head-to-head differentials, league ownership)
├── transfers.py  # transfer suggester (top-10k ownership and moves,
│                 #   expected points gain, rank impact and haul risk)
├── plans.py      # top-10k planner (trends, projected EO, likely moves,
│                 #   fixture swings, chips and free transfers left)
└── pipeline.py   # orchestrates the four stages, exports dashboard.json
```

## Tech stack

Python · pandas · requests · pytest · vanilla JS/SVG (no chart library,
so the dashboard is a single dependency-free static page) · GitHub Actions ·
GitHub Pages.

## Running it yourself

```bash
git clone <this-repo-url>
cd fpl-analytics
pip install -e .

# find your entry ID: open your team on fantasy.premierleague.com,
# it's the number in the URL — fantasy.premierleague.com/entry/<id>/event/<gw>
python -m fpl_analytics.pipeline <your_entry_id>

# serve the dashboard locally
python -m http.server --directory dashboard 8000
# open http://localhost:8000
```

That writes `data/processed/dashboard.json` (+ CSVs for Excel) and mirrors
it to `dashboard/data/dashboard.json`, which the dashboard reads directly —
no backend needed.

### Running the tests

```bash
pip install pytest
pytest tests/ -v
```

### Automating it (GitHub Actions)

1. Push this repo to GitHub.
2. **Settings → Secrets and variables → Actions → Variables** — add
   `FPL_ENTRY_ID` set to your entry ID (or edit `DEFAULT_ENTRY_ID` in
   `.github/workflows/update_data.yml`).
3. **Settings → Pages** — set Source to "GitHub Actions".
4. Run the **"Update FPL data & deploy dashboard"** workflow once manually
   (Actions tab → select it → "Run workflow") to generate the first live
   deploy. After that it runs daily on its own (03:00 UTC, just after FPL's
   overnight price changes; GitHub often starts scheduled runs a few hours
   late). Adjust the cron in `.github/workflows/update_data.yml` if needed.

### Daily team value and price history

Every run appends one dated snapshot (instead of overwriting) to two tables
in `data/powerbi/`, built by `src/fpl_analytics/history.py`:

- `fact_value_daily.csv`: one row per day with the market value of the 15
  players picked for the current gameweek, the bank, the total, the change
  since the previous day, and how many of my players rose or fell.
- `fact_price_daily.csv`: one row per player per day with price, price
  change, ownership, transfers in/out this gameweek, and whether I own them.

Running twice on the same day replaces that day's rows. The value is market
value; selling value can be lower because FPL only returns half of a price
rise. Transfers for the next gameweek appear after its deadline, since the
public API only shows the squad picked for the current gameweek.

### Rival tracker (mini-leagues)

`src/fpl_analytics/rivals.py` pulls the standings of the tracked mini-leagues,
every manager's gameweek history, and every manager's picks for the current
gameweek. It writes `dashboard/data/rivals.json` for the dashboard and three
tables to `data/powerbi/`:

- `dim_league_entry.csv`: one row per manager per league (names, rank, total).
- `fact_league_gw.csv`: one row per manager per gameweek with points, hits,
  chip, league rank that week and the gap to me (+ means I'm ahead).
- `fact_league_picks.csv`: who owned and captained whom. The API gives one
  gameweek's picks per call, so each run saves the current gameweek and keeps
  the earlier ones already in the file.

Choose the leagues with the number in the league's URL
(`fantasy.premierleague.com/leagues/<id>/standings/c`):

```bash
python -m fpl_analytics.pipeline <your_entry_id> --leagues 26756,123456
```

In GitHub Actions, set the repo variable `FPL_LEAGUE_IDS` (same place as
`FPL_ENTRY_ID`), or change `DEFAULT_LEAGUE_IDS` in the workflow. `auto` (or
leaving it empty) picks your smallest private league. Big public leagues are
cut to their top 50 managers plus you. If the league fetch fails, the rest of
the pipeline still finishes.

### Demo data

This repo ships with sample data (`scripts/generate_demo_data.py`) so the
dashboard works out of the box before you've connected a real entry ID —
you'll see a "Sample data" banner until you run the pipeline for real.
Regenerate it with:

```bash
python scripts/generate_demo_data.py
python -c "from fpl_analytics import pipeline; pipeline.run_from_raw(<entry_id>)"
```

## Power BI report

The pipeline also writes a Power BI-ready star schema to `data/powerbi/`
(`dim_player`, `dim_team`, `dim_gameweek`, `fact_player_gw`, `fact_my_squad`,
`fact_my_gw`, `fact_team_fixture`). Everything needed to build the report is
in [`powerbi/`](powerbi/): Power Query loaders, DAX measures, a theme and a
step-by-step [build guide](powerbi/BUILD_GUIDE.md). The same tables work in
Tableau or Excel.

## Possible extensions

- Captaincy optimizer (expected points by fixture/form, ranked across your squad)
- Transfer suggestions weighted by your remaining budget and free transfers
- Historical season-over-season trends once more data has accumulated

## License

MIT — do whatever you like with it.
