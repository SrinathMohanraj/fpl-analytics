/* Friend page engine: builds the dashboard's three data files (dashboard,
 * transfers, rivals) for any FPL team, in the visitor's browser.
 *
 * It mirrors the Python pipeline (src/fpl_analytics/*.py) step by step, using
 * data/friend_shared.json for everything that doesn't depend on the team
 * (every player's expected points, real points, the top-10k sample). The
 * visitor's own team is read from the FPL site through a public relay and is
 * never sent anywhere else. If you change a model in Python, change it here
 * too (the function names match).
 */
(function (global) {
  "use strict";

  var FPL = "https://fantasy.premierleague.com/api/";
  // Browsers can't read the FPL site directly (no CORS), so requests go
  // through a free public relay. If one fails, the next is tried.
  var RELAYS = [
    function (u) { return "https://proxy.cors.dev/" + u; },
    function (u) { return "https://api.allorigins.win/raw?url=" + encodeURIComponent(u); },
  ];

  // ---- constants (same as the Python modules) --------------------------------
  var FORM_WINDOW = 4;                                     // captain.py
  var STATUS_AVAILABILITY = { a: 1, d: 0.5, i: 0, s: 0, u: 0, n: 0 };
  var FORMATION = { GKP: [1, 1], DEF: [3, 5], MID: [2, 5], FWD: [1, 3] };  // lineup.py
  var OUTFIELD = ["DEF", "MID", "FWD"];
  var BORDERLINE = 1.0;
  var TOP_N = 10000, PAGE_SIZE = 50, HORIZON = 3, HIT_COST = 4, MAX_FREE_TRANSFERS = 5;  // transfers.py
  var HAUL_POINTS = 12, SHIELD_EO = 0.5, DIFFERENTIAL_EO = 0.10, MIN_GAIN = 0.5;
  var MAX_PER_OUT = 3, MAX_SUGGESTIONS = 15, THREAT_EO = 0.30;
  var FORMATION_MIN = { GKP: 1, DEF: 3, MID: 2, FWD: 1 }, BENCH_WEIGHT = 0.1;
  var OVERALL_LEAGUE_ID = 314;
  var MAX_MEMBERS = 50, UNIQUE_MAX_OWNERS = 2, TEMPLATE_MIN_SHARE = 0.5;  // rivals.py
  var POS = { 1: "GKP", 2: "DEF", 3: "MID", 4: "FWD" };
  var WORKERS = 6;

  // ---- small helpers ----------------------------------------------------------
  // Python's rounding (ties go to the even digit: 7.25 -> "7.2"), so the
  // numbers and reasons read exactly like the main dashboard's
  function pyFixed(x, n) {
    if (!isFinite(x)) return String(x);
    var tail = Math.abs(x).toFixed(Math.min(100, n + 25));
    tail = tail.slice(tail.indexOf(".") + 1 + n);
    if (/^50*$/.test(tail)) {
      var f = Math.pow(10, n), v = Math.floor(Math.abs(x) * f);
      if (v % 2 === 1) v += 1;
      return (x < 0 && v ? "-" : "") + (v / f).toFixed(n);
    }
    return x.toFixed(n);
  }
  function r2(x) { return Number(pyFixed(x, 2)); }
  function rn(x, n) { return Number(pyFixed(x, n)); }
  function sum(a) { return a.reduce(function (s, x) { return s + x; }, 0); }
  function fmtSigned1(x) { return (x >= 0 ? "+" : "") + pyFixed(x, 1); }
  function fmtSignedInt(x) { return (x >= 0 ? "+" : "-") + Math.abs(x).toLocaleString("en-GB"); }

  function fetchJson(url, ms) {
    var ctl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var t = ctl ? setTimeout(function () { ctl.abort(); }, ms || 20000) : null;
    return fetch(url, ctl ? { signal: ctl.signal } : {}).then(function (r) {
      if (t) clearTimeout(t);
      if (!r.ok) { var e = new Error("HTTP " + r.status); e.status = r.status; throw e; }
      return r.json();
    }, function (e) { if (t) clearTimeout(t); throw e; });
  }
  function fpl(path) {
    var i = 0;
    function next(lastErr) {
      if (i >= RELAYS.length) return Promise.reject(lastErr);
      var url = RELAYS[i++](FPL + path);
      return fetchJson(url).catch(function (e) {
        if (e.status === 404) throw e;
        return next(e);
      });
    }
    return next();
  }
  // fn(item) for each item, a few at a time; a failed call gives null
  function parallel(items, fn, workers) {
    var out = new Array(items.length), i = 0;
    function worker() {
      if (i >= items.length) return Promise.resolve();
      var k = i++;
      return Promise.resolve().then(function () { return fn(items[k]); })
        .then(function (v) { out[k] = v; }, function () { out[k] = null; })
        .then(worker);
    }
    var ws = [];
    for (var w = 0; w < Math.min(workers || WORKERS, items.length); w++) ws.push(worker());
    return Promise.all(ws).then(function () { return out; });
  }

  // ---- shared player data ----------------------------------------------------
  function Shared(raw) {
    var P = raw.players, n = P.id.length;
    this.raw = raw;
    this.idx = {};
    this.teamShort = {}; this.teamName = {};
    var self = this;
    raw.teams.forEach(function (t) { self.teamShort[t.id] = t.short; self.teamName[t.id] = t.name; });
    this.players = {};
    for (var k = 0; k < n; k++) {
      var id = P.id[k];
      this.idx[id] = k;
      var chance = P.chance_of_playing_next_round[k];
      this.players[id] = {
        id: id, web_name: P.web_name[k], team_id: P.team[k], team: this.teamShort[P.team[k]] || "",
        team_name: this.teamName[P.team[k]] || "", position: POS[P.element_type[k]],
        element_type: P.element_type[k], now_cost: P.now_cost[k], price_m: P.now_cost[k] / 10,
        cost_change_start: P.cost_change_start[k] || 0, status: P.status[k],
        chance: chance, selected_by_percent: P.selected_by_percent[k],
        total_points: P.total_points[k], transfers_in_event: P.transfers_in_event[k] || 0,
        transfers_out_event: P.transfers_out_event[k] || 0,
        first_name: P.first_name[k], second_name: P.second_name[k],
        // availability_from_bootstrap: chance of playing, else from the status flag
        availability: chance != null ? chance / 100 : (STATUS_AVAILABILITY[P.status[k]] != null ? STATUS_AVAILABILITY[P.status[k]] : 1),
      };
    }
    this.nextGw = raw.next_gameweek;
    this.horizon = raw.horizon || [];
  }
  Shared.prototype.player = function (id) {
    return this.players[id] || { id: id, web_name: String(id), team: "", team_name: "", position: "", price_m: 0, availability: 1 };
  };
  // captain.score_players row for the next gameweek (with injury flags)
  Shared.prototype.next = function (id) {
    var a = this.raw.ahead[String(this.nextGw)], k = this.idx[id], p = this.player(id);
    if (!a || k == null) return null;
    return {
      player_id: id, web_name: p.web_name, position: p.position, team_id: p.team_id,
      expected_points: a.expected_points[k], form: a.form[k], season_ppg: a.season_ppg[k], threat: a.threat[k],
      minutes_security: a.minutes_security[k], fixture_factor: a.fixture_factor[k], n_fixtures: a.n_fixtures[k],
      fdr: a.fdr[k], fixtures: a.fixtures[k], availability: a.availability[k], xg: a.xg[k], xa: a.xa[k],
    };
  };
  Shared.prototype.xpAt = function (gw, id) {  // expected points for any gameweek on file
    var k = this.idx[id];
    var a = this.raw.ahead[String(gw)];
    if (a) return k == null ? 0 : a.expected_points[k] || 0;
    var p = this.raw.past[String(gw)];
    return p && k != null ? p.xp[k] || 0 : 0;
  };
  Shared.prototype.ppgAt = function (gw, id) {
    var k = this.idx[id], p = this.raw.past[String(gw)];
    return p && k != null ? p.ppg[k] || 0 : 0;
  };
  Shared.prototype.live = function (gw, id) {
    var l = this.raw.live[String(gw)], k = this.idx[id];
    return l && k != null ? { pts: l.pts[k], min: l.min[k] } : { pts: 0, min: 0 };
  };
  Shared.prototype.finished = function (gw) {
    return this.raw.events.some(function (e) { return e.id === gw && e.finished; });
  };

  // ---- captain.py ---------------------------------------------------------------
  function captainReason(r) {
    if (r.n_fixtures === 0) return "No fixture this gameweek";
    if (r.availability === 0) return "Flagged injured or suspended";
    var parts = [];
    if (r.n_fixtures > 1) parts.push("Double gameweek");
    parts.push(pyFixed(r.season_ppg, 1) + " pts/game this season, " + pyFixed(r.form, 1) + " in last " + FORM_WINDOW);
    var ease = r.fdr <= 2 ? "easy" : (r.fdr >= 4 ? "tough" : "average");
    parts.push(ease + " fixture");
    if (r.xg + r.xa >= 0.4) parts.push("xGI " + pyFixed((r.xg + r.xa), 2) + "/GW");
    if (r.minutes_security < 0.7) parts.push("minutes at risk");
    if (r.availability > 0 && r.availability < 1) parts.push("injury doubt");
    return parts.join("; ");
  }
  function byXpDesc(a, b) { return b.expected_points - a.expected_points; }

  function captainPicker(S, squadIds, benchIds, picksByGw) {
    var gw = S.nextGw, ranking = [];
    if (gw != null) {
      ranking = squadIds.map(function (id) { return S.next(id); }).filter(Boolean).sort(byXpDesc);
      ranking = ranking.map(function (r, i) {
        return {
          gameweek: gw, rank: i + 1, player_id: r.player_id, web_name: r.web_name, position: r.position,
          on_bench: benchIds.indexOf(r.player_id) >= 0, fixtures: r.fixtures, expected_points: r.expected_points,
          form: r2(r.form), season_ppg: r2(r.season_ppg), threat: r2(r.threat), minutes_security: r2(r.minutes_security),
          fixture_factor: r2(r.fixture_factor), availability: r.availability, reason: captainReason(r),
        };
      });
    }
    // backtest: the picker's choice from my XI vs my captain vs the best
    var bt = [];
    Object.keys(picksByGw).map(Number).sort(function (a, b) { return a - b; }).forEach(function (g) {
      if (g < 3 || !S.raw.past[String(g)]) return;
      var picks = picksByGw[g]; if (!picks) return;
      var xi = picks.picks.filter(function (p) { return p.position <= 11; });
      var pts = {}; xi.forEach(function (p) { pts[p.element] = S.live(g, p.element).pts; });
      var ranked = xi.map(function (p) { return { id: p.element, x: S.xpAt(g, p.element) }; })
        .sort(function (a, b) { return b.x - a.x; });
      var pick = ranked[0];
      var mine = xi.filter(function (p) { return p.is_captain; })[0] || xi[0];
      var bestId = xi.reduce(function (b, p) { return b == null || pts[p.element] > pts[b] ? p.element : b; }, null);
      var row = {
        gameweek: g, picker_captain: S.player(pick.id).web_name, picker_expected: pick.x,
        picker_points: pts[pick.id], my_captain: S.player(mine.element).web_name, my_points: pts[mine.element],
        best_captain: S.player(bestId).web_name, best_points: pts[bestId],
      };
      row.picker_vs_me = row.picker_points - row.my_points;
      row.my_regret = row.best_points - row.my_points;
      row.picker_regret = row.best_points - row.picker_points;
      bt.push(row);
    });
    var summary = {};
    if (bt.length) {
      summary = {
        gameweeks: bt.length, from_gw: bt[0].gameweek, to_gw: bt[bt.length - 1].gameweek,
        picker_points: sum(bt.map(function (r) { return r.picker_points; })),
        my_points: sum(bt.map(function (r) { return r.my_points; })),
        best_points: sum(bt.map(function (r) { return r.best_points; })),
        picker_gain: sum(bt.map(function (r) { return r.picker_vs_me; })),
        picker_better_weeks: bt.filter(function (r) { return r.picker_vs_me > 0; }).length,
        picker_worse_weeks: bt.filter(function (r) { return r.picker_vs_me < 0; }).length,
        picker_hits: bt.filter(function (r) { return r.picker_regret === 0; }).length,
        my_hits: bt.filter(function (r) { return r.my_regret === 0; }).length,
      };
    }
    return { next_gameweek: gw, ranking: ranking, backtest: bt, summary: summary };
  }

  // ---- lineup.py -------------------------------------------------------------------
  function orderRows(rows, value) {
    return rows.slice().sort(function (a, b) {
      return (b[value] - a[value]) || ((b.season_ppg || 0) - (a.season_ppg || 0)) || (a.player_id - b.player_id);
    });
  }
  function pickLineup(rows, value) {
    value = value || "expected_points";
    var byPos = {}, counts = {};
    Object.keys(FORMATION).forEach(function (p) { byPos[p] = orderRows(rows.filter(function (r) { return r.position === p; }), value); });
    rows.forEach(function (r) { counts[r.position] = (counts[r.position] || 0) + 1; });
    var best = null, bestTotal = null;
    for (var d = 3; d <= 5; d++) for (var m = 2; m <= 5; m++) for (var f = 1; f <= 3; f++) {
      if (d + m + f !== 10 || d > (counts.DEF || 0) || m > (counts.MID || 0) || f > (counts.FWD || 0)) continue;
      var n = { GKP: 1, DEF: d, MID: m, FWD: f };
      var total = sum(Object.keys(FORMATION).map(function (p) { return sum(byPos[p].slice(0, n[p]).map(function (r) { return r[value]; })); }));
      if (bestTotal == null || total > bestTotal + 1e-9) { best = n; bestTotal = total; }
    }
    if (!best) throw new Error("squad can't field a legal XI");
    var starters = [];
    Object.keys(FORMATION).forEach(function (p) { starters = starters.concat(byPos[p].slice(0, best[p])); });
    var inXi = {}; starters.forEach(function (r) { inXi[r.player_id] = true; });
    var rest = rows.filter(function (r) { return !inXi[r.player_id]; });
    var ordered = starters.concat(orderRows(rest.filter(function (r) { return r.position === "GKP"; }), value),
      orderRows(rest.filter(function (r) { return r.position !== "GKP"; }), value));
    return ordered.map(function (r, i) { return Object.assign({}, r, { slot: i + 1, starts: i < 11 }); });
  }
  function counts(rows) { var c = {}; rows.forEach(function (r) { c[r.position] = (c[r.position] || 0) + 1; }); return c; }
  function legal(c) { return Object.keys(FORMATION).every(function (p) { var v = c[p] || 0; return v >= FORMATION[p][0] && v <= FORMATION[p][1]; }); }
  function canSwap(xi, outPos, inPos) {
    var c = counts(xi); c[outPos] = (c[outPos] || 0) - 1; c[inPos] = (c[inPos] || 0) + 1; return legal(c);
  }
  function edge(a, b) {
    if (b.n_fixtures === 0 && a.n_fixtures > 0) return b.web_name + " has no fixture";
    if (b.availability < a.availability) return b.web_name + " is an injury doubt";
    if (a.n_fixtures > b.n_fixtures) return "double gameweek";
    var diffs = [];
    function add(w, aGood, text) { diffs.push([w, aGood, text]); }
    if (Math.abs(a.fixture_factor - b.fixture_factor) >= 0.1) {
      var g1 = a.fixture_factor > b.fixture_factor ? a : b;
      add(Math.abs(a.fixture_factor - b.fixture_factor) * 4, g1 === a, "easier fixture (" + g1.fixtures + ")");
    }
    if (Math.abs(a.minutes_security - b.minutes_security) >= 0.15) {
      var g2 = a.minutes_security > b.minutes_security ? a : b;
      add(Math.abs(a.minutes_security - b.minutes_security) * 4, g2 === a, "surer of minutes (" + pyFixed((g2.minutes_security * 90), 0) + " min avg)");
    }
    if (Math.abs(a.season_ppg - b.season_ppg) >= 0.5) {
      var g3 = a.season_ppg > b.season_ppg ? a : b;
      add(Math.abs(a.season_ppg - b.season_ppg), g3 === a, "better season (" + pyFixed(g3.season_ppg, 1) + " pts/game)");
    }
    if (Math.abs(a.form - b.form) >= 1.0) {
      var g4 = a.form > b.form ? a : b;
      add(Math.abs(a.form - b.form) * 0.5, g4 === a, "better form (" + pyFixed(g4.form, 1) + " pts in last " + FORM_WINDOW + ")");
    }
    if (Math.abs(a.threat - b.threat) >= 0.5) {
      var g5 = a.threat > b.threat ? a : b;
      add(Math.abs(a.threat - b.threat), g5 === a, "more xG/xA");
    }
    var sorted = diffs.slice().sort(function (x, y) { return y[0] - x[0]; });
    var mine = sorted.filter(function (d) { return d[1]; }), theirs = sorted.filter(function (d) { return !d[1]; });
    var text = mine.slice(0, 2).map(function (d) { return d[2]; }).join(", ") || "slightly higher expected points";
    if (theirs.length) text += "; " + b.web_name + " has " + theirs[0][2];
    return text;
  }
  function cap(t) { return t.charAt(0).toUpperCase() + t.slice(1); }
  function explain(lineup) {
    var xi = lineup.filter(function (r) { return r.starts; }), bench = lineup.filter(function (r) { return !r.starts; });
    var rows = {}; lineup.forEach(function (r) { rows[r.player_id] = r; });
    var rival = {}, margin = {};
    xi.forEach(function (s) {
      var opts = bench.filter(function (b) { return (b.position === "GKP") === (s.position === "GKP") && canSwap(xi, s.position, b.position); });
      if (opts.length) {
        var b = opts.reduce(function (m, r) { return r.expected_points > m.expected_points ? r : m; });
        rival[s.player_id] = b.player_id; margin[s.player_id] = s.expected_points - b.expected_points;
      }
    });
    bench.forEach(function (b) {
      var opts = xi.filter(function (s) { return (b.position === "GKP") === (s.position === "GKP") && canSwap(xi, s.position, b.position); });
      if (opts.length) {
        var s = opts.reduce(function (m, r) { return r.expected_points < m.expected_points ? r : m; });
        rival[b.player_id] = s.player_id; margin[b.player_id] = s.expected_points - b.expected_points;
      }
    });
    return lineup.map(function (r) {
      var out = Object.assign({}, r);
      out.rival = rival[r.player_id] != null ? rows[rival[r.player_id]].web_name : null;
      out.margin = margin[r.player_id] != null ? r2(margin[r.player_id]) : null;
      out.borderline = out.margin != null && out.margin < BORDERLINE && r.position !== "GKP";
      var other = rows[rival[r.player_id]];
      if (out.borderline && other) {
        out.reason = r.starts
          ? "Close call: starts over " + other.web_name + " by " + pyFixed(out.margin, 1) + " xP. " + cap(edge(r, other)) + "."
          : "Close call: " + pyFixed(out.margin, 1) + " xP behind " + other.web_name + ". " + cap(edge(other, r)) + ".";
      } else if (r.position === "GKP" && !r.starts) {
        out.reason = "Backup keeper (only comes on if the starter doesn't play)";
      } else {
        out.reason = captainReason(r);
      }
      return out;
    });
  }
  function autoSubs(lineup, minutes) {
    var lu = lineup.slice().sort(function (a, b) { return a.slot - b.slot; });
    var xi = lu.filter(function (r) { return r.slot <= 11; }), bench = lu.filter(function (r) { return r.slot > 11; });
    var counting = {}; xi.forEach(function (r) { counting[r.player_id] = r.position; });
    var used = {}, subs = [];
    xi.forEach(function (s) {
      if ((minutes[s.player_id] || 0) > 0) return;
      for (var i = 0; i < bench.length; i++) {
        var b = bench[i];
        if (used[b.player_id] || (minutes[b.player_id] || 0) <= 0) continue;
        if ((b.position === "GKP") !== (s.position === "GKP")) continue;
        var trial = Object.assign({}, counting);
        delete trial[s.player_id];
        trial[b.player_id] = b.position;
        var c = {}; Object.keys(trial).forEach(function (k) { c[trial[k]] = (c[trial[k]] || 0) + 1; });
        if (OUTFIELD.every(function (p) { return (c[p] || 0) >= FORMATION[p][0]; })) {
          counting = trial; used[b.player_id] = true; subs.push([s.player_id, b.player_id]);
          break;
        }
      }
    });
    return { counting: Object.keys(counting).map(Number), subs: subs };
  }
  function lineupDecider(S, squadIds, currentXi, picksByGw, history) {
    var gw = S.nextGw, lineup = [];
    if (gw != null) {
      var scored = squadIds.map(function (id) { return S.next(id); }).filter(Boolean);
      var lu = explain(pickLineup(scored));
      var byXp = lu.slice().sort(function (a, b) { return b.expected_points - a.expected_points; });
      var capId = byXp[0] && byXp[0].player_id, viceId = byXp[1] && byXp[1].player_id;
      var cur = {}; currentXi.forEach(function (id) { cur[id] = true; });
      lineup = lu.map(function (r) {
        var curStart = !!cur[r.player_id];
        return {
          gameweek: gw, slot: r.slot,
          role: r.slot <= 11 ? "Start" : (r.position === "GKP" ? "Bench GK" : "Bench " + (r.slot - 12)),
          player_id: r.player_id, web_name: r.web_name, position: r.position, fixtures: r.fixtures,
          expected_points: r.expected_points, starts: r.starts, is_captain: r.player_id === capId,
          is_vice_captain: r.player_id === viceId, currently_starting: curStart,
          change: r.starts && !curStart ? "Start him" : (curStart && !r.starts ? "Bench him" : ""),
          borderline: r.borderline, rival: r.rival, margin: r.margin,
          minutes_security: r2(r.minutes_security), availability: r.availability, reason: r.reason,
        };
      });
    }
    // backtest: bench points I left vs the decider, with automatic subs
    var official = {}; (history.current || []).forEach(function (h) { official[h.event] = h.points_on_bench; });
    var bt = [];
    Object.keys(picksByGw).map(Number).sort(function (a, b) { return a - b; }).forEach(function (g) {
      if (g < 3 || !S.finished(g) || !S.raw.past[String(g)]) return;
      var picks = picksByGw[g]; if (!picks) return;
      var sq = picks.picks.map(function (p) { return { player_id: p.element, position: S.player(p.element).position, slot: p.position, multiplier: p.multiplier }; });
      if (sq.some(function (r) { return r.slot > 11 && r.multiplier > 0; })) return;  // Bench Boost
      var pts = {}, mins = {};
      sq.forEach(function (r) { var l = S.live(g, r.player_id); pts[r.player_id] = l.pts; mins[r.player_id] = l.min; });
      var total = sum(sq.map(function (r) { return pts[r.player_id] || 0; }));
      var myCount = autoSubs(sq, mins).counting;
      var myXiPts = sum(myCount.map(function (p) { return pts[p] || 0; }));
      var scoredRows = sq.map(function (r) { return { player_id: r.player_id, position: r.position, expected_points: S.xpAt(g, r.player_id), season_ppg: S.ppgAt(g, r.player_id) }; });
      var pick = pickLineup(scoredRows);
      var pk = autoSubs(pick, mins);
      var pkXiPts = sum(pk.counting.map(function (p) { return pts[p] || 0; }));
      var myXi = {}, pkXi = {};
      sq.forEach(function (r) { if (r.slot <= 11) myXi[r.player_id] = true; });
      pick.forEach(function (r) { if (r.starts) pkXi[r.player_id] = true; });
      var byPts = function (a, b) { return (pts[b] || 0) - (pts[a] || 0); };
      var swappedIn = Object.keys(pkXi).map(Number).filter(function (p) { return !myXi[p]; }).sort(byPts);
      var swappedOut = Object.keys(myXi).map(Number).filter(function (p) { return !pkXi[p]; }).sort(byPts);
      var fmt = function (ids) { return ids.map(function (p) { return S.player(p).web_name + " (" + pyFixed((pts[p] || 0), 0) + ")"; }).join(", "); };
      var bestRows = sq.map(function (r) { return { player_id: r.player_id, position: r.position, actual: pts[r.player_id] || 0 }; });
      var bestLu = pickLineup(bestRows, "actual");
      var best = sum(bestLu.filter(function (r) { return r.starts; }).map(function (r) { return r.actual; }));
      bt.push({
        gameweek: g, squad_points: total, my_xi_points: myXiPts, my_bench_points: total - myXiPts,
        official_bench_points: official[g] != null ? official[g] : null,
        decider_xi_points: pkXiPts, decider_bench_points: total - pkXiPts, best_xi_points: best,
        best_bench_points: total - best, decider_vs_me: pkXiPts - myXiPts, decider_started: fmt(swappedIn),
        decider_benched: fmt(swappedOut), decider_auto_subs: pk.subs.length,
      });
    });
    var summary = {};
    if (bt.length) {
      summary = {
        gameweeks: bt.length, from_gw: bt[0].gameweek, to_gw: bt[bt.length - 1].gameweek,
        my_bench_points: sum(bt.map(function (r) { return r.my_bench_points; })),
        decider_bench_points: sum(bt.map(function (r) { return r.decider_bench_points; })),
        best_bench_points: sum(bt.map(function (r) { return r.best_bench_points; })),
        points_saved: sum(bt.map(function (r) { return r.decider_vs_me; })),
        max_saveable: sum(bt.map(function (r) { return r.my_bench_points - r.best_bench_points; })),
        decider_better_weeks: bt.filter(function (r) { return r.decider_vs_me > 0; }).length,
        decider_worse_weeks: bt.filter(function (r) { return r.decider_vs_me < 0; }).length,
        same_weeks: bt.filter(function (r) { return r.decider_vs_me === 0; }).length,
      };
    }
    if (lineup.length) {
      summary.next_gw_xp_decider = r2(sum(lineup.filter(function (r) { return r.starts; }).map(function (r) { return r.expected_points; })));
      summary.next_gw_xp_current = r2(sum(lineup.filter(function (r) { return r.currently_starting; }).map(function (r) { return r.expected_points; })));
      summary.next_gw_changes = lineup.filter(function (r) { return r.change === "Start him"; }).length;
    }
    return { next_gameweek: gw, lineup: lineup, backtest: bt, summary: summary };
  }

  // ---- transfers.py: budget, free transfers -----------------------------------------
  function sellingPrices(S, picks, transfers) {
    var bought = {};
    (transfers || []).slice().sort(function (a, b) { return String(a.time || "").localeCompare(String(b.time || "")); })
      .forEach(function (t) { if (t.element_in_cost != null) bought[t.element_in] = t.element_in_cost; });
    var out = {};
    picks.picks.forEach(function (pk) {
      var e = S.players[pk.element] || { now_cost: 0, cost_change_start: 0 };
      var now = e.now_cost, paid = bought[pk.element] != null ? bought[pk.element] : now - (e.cost_change_start || 0);
      var sell = now > paid ? paid + Math.floor((now - paid) / 2) : now;
      out[pk.element] = sell / 10;
    });
    return out;
  }
  function freeTransfersEstimate(history, nextGw) {
    var chips = {}; (history.chips || []).forEach(function (c) { chips[c.event] = c.name; });
    var made = {}; (history.current || []).forEach(function (g) { made[g.event] = g.event_transfers || 0; });
    var gws = Object.keys(made).map(Number);
    if (!gws.length) return 1;
    var ft = 1, end = nextGw != null ? nextGw : Math.max.apply(null, gws) + 1;
    for (var gw = Math.min.apply(null, gws) + 1; gw < end; gw++) {
      if (gw in made) {
        if (chips[gw] === "wildcard" || chips[gw] === "freehit") ft = Math.min(MAX_FREE_TRANSFERS, ft + 1);
        else ft = Math.min(MAX_FREE_TRANSFERS, Math.max(0, ft - made[gw]) + 1);
      } else ft = Math.min(MAX_FREE_TRANSFERS, ft + 1);
    }
    return ft;
  }

  // ---- planned.py: next-gameweek squad (transfers FPL already shows) ------------------
  function applyTransfers(S, basePicks, moves, transfers) {
    var sell = sellingPrices(S, basePicks, transfers);
    var picks = JSON.parse(JSON.stringify(basePicks));
    var hist = picks.entry_history = picks.entry_history || {};
    var bank = hist.bank || 0, applied = [], notes = [];
    function name(pid) { var e = S.players[pid]; return e ? e.web_name + " (" + e.team + ")" : "player " + pid; }
    moves.forEach(function (mv) {
      var outId = mv[0], inId = mv[1], src = mv[2];
      var squad = {}; picks.picks.forEach(function (pk) { squad[pk.element] = pk; });
      if (!squad[outId] && squad[inId]) return;
      if (!squad[outId]) { notes.push(name(outId) + " isn't in the squad, so " + name(outId) + " -> " + name(inId) + " was skipped"); return; }
      if (squad[inId] || !S.players[inId]) { notes.push(name(inId) + " is already in the squad (or unknown); skipped"); return; }
      if (S.players[outId].element_type !== S.players[inId].element_type) { notes.push(name(outId) + " -> " + name(inId) + " skipped: different positions"); return; }
      var club = Object.keys(squad).filter(function (pid) { return Number(pid) !== outId && (S.players[pid] || {}).team_id === S.players[inId].team_id; }).length;
      if (club >= 3) { notes.push(name(outId) + " -> " + name(inId) + " skipped: already 3 from that club"); return; }
      var outPrice = Math.round((sell[outId] != null ? sell[outId] : S.players[outId].now_cost / 10) * 10);
      var inPrice = S.players[inId].now_cost;
      squad[outId].element = inId;
      bank += outPrice - inPrice;
      sell[inId] = inPrice / 10;
      applied.push({ out_id: outId, out_name: name(outId), in_id: inId, in_name: name(inId), sell_m: outPrice / 10, buy_m: inPrice / 10, source: src });
    });
    hist.bank = bank;
    if (bank < 0) notes.push("Bank would be £" + pyFixed((bank / 10), 1) + "m: these transfers cost more than the bank holds");
    return { picks: picks, applied: applied, notes: notes };
  }
  function nextSquad(S, entryPicks, transfers, current) {
    var moves = [], gw = S.nextGw;
    if (gw != null && gw > current) {
      (transfers || []).slice().sort(function (a, b) { return String(a.time || "").localeCompare(String(b.time || "")); })
        .forEach(function (t) { if (t.event === gw) moves.push([t.element_out, t.element_in, "FPL"]); });
    }
    var r = applyTransfers(S, entryPicks, moves, transfers);
    return { picks: r.picks, gameweek: gw, applied: r.applied, notes: r.notes, plan_file: null };
  }
  function nextSquadSection(S, entryPicks, nxt, transfers, ft, current) {
    if (nxt.gameweek == null) return {};
    var a = S.raw.ahead[String(nxt.gameweek)];
    var pool = S.raw.players.id.map(function (id, k) {
      var p = S.players[id];
      return { id: id, name: p.web_name, team: p.team, pos: p.position, price: p.price_m,
        xp: a ? a.expected_points[k] || 0 : 0, fix: a ? a.fixtures[k] || "" : "", status: p.status };
    });
    var bySlot = function (x, y) { return x.position - y.position; };
    var sell = sellingPrices(S, entryPicks, transfers), sellM = {};
    Object.keys(sell).forEach(function (k) { sellM[String(k)] = sell[k]; });
    return {
      gameweek: nxt.gameweek, current_gameweek: current,
      base_ids: entryPicks.picks.slice().sort(bySlot).map(function (p) { return p.element; }),
      squad_ids: nxt.picks.picks.slice().sort(bySlot).map(function (p) { return p.element; }),
      base_bank_m: ((entryPicks.entry_history || {}).bank || 0) / 10,
      bank_m: ((nxt.picks.entry_history || {}).bank || 0) / 10,
      sell_m: sellM, free_transfers: ft, applied: nxt.applied, notes: nxt.notes, plan_file: null, pool: pool,
    };
  }

  // ---- clean.py + squad.py -------------------------------------------------------------
  function historyRows(history, entry) {
    var rows = (history.current || []).map(function (h) {
      return { gameweek: h.event, points: h.points, total_points: h.total_points, gw_rank: h.rank,
        overall_rank: h.overall_rank, bank: h.bank / 10, team_value: h.value / 10,
        transfers_made: h.event_transfers, transfer_cost: h.event_transfers_cost, bench_points: h.points_on_bench };
    });
    // apply_entry_summary: the overview matches the FPL site during a live gameweek
    var gw = entry.current_event;
    rows.forEach(function (r) {
      if (r.gameweek !== gw) return;
      if (entry.summary_event_points != null) r.points = entry.summary_event_points;
      if (entry.summary_event_rank != null) r.gw_rank = entry.summary_event_rank;
      if (entry.summary_overall_points != null) r.total_points = entry.summary_overall_points;
      if (entry.summary_overall_rank != null) r.overall_rank = entry.summary_overall_rank;
    });
    return rows;
  }
  function seasonSummary(entry, rows) {
    var latest = rows[rows.length - 1];
    var best = rows.reduce(function (b, r) { return !b || r.points > b.points ? r : b; }, null);
    var worst = rows.reduce(function (b, r) { return !b || r.points < b.points ? r : b; }, null);
    return {
      manager_name: ((entry.player_first_name || "") + " " + (entry.player_last_name || "")).trim(),
      team_name: entry.name, current_gameweek: latest.gameweek, total_points: latest.total_points,
      overall_rank: latest.overall_rank, rank_climbed: rows[0].overall_rank - latest.overall_rank,
      team_value: latest.team_value, bank: latest.bank,
      total_bench_points_wasted: sum(rows.map(function (r) { return r.bench_points; })),
      total_transfer_cost: sum(rows.map(function (r) { return r.transfer_cost; })),
      best_gameweek: { gw: best.gameweek, points: best.points }, worst_gameweek: { gw: worst.gameweek, points: worst.points },
    };
  }
  function currentSquad(S, picks) {
    var rows = picks.picks.slice().sort(function (a, b) { return a.position - b.position; }).map(function (pk) {
      var p = S.player(pk.element);
      return { squad_slot: pk.position, element: pk.element, position: p.position, web_name: p.web_name,
        team_name: p.team_name, price_m: p.price_m, multiplier: pk.multiplier,
        role: pk.is_captain ? "Captain" : (pk.is_vice_captain ? "Vice-Captain" : ""), starting: pk.multiplier > 0 };
    });
    var strip = function (r) { var o = Object.assign({}, r); delete o.starting; return o; };
    var c = rows.filter(function (r) { return r.role === "Captain"; })[0];
    return { starting_xi: rows.filter(function (r) { return r.starting; }).map(strip),
      bench: rows.filter(function (r) { return !r.starting; }).map(strip), captain: c ? c.web_name : null };
  }
  // Team value per gameweek (my dashboard saves it daily; for a visitor we
  // only have FPL's end-of-gameweek values)
  function valueHistory(S, rows) {
    var deadline = {}; S.raw.events.forEach(function (e) { deadline[e.id] = String(e.deadline_time || "").slice(0, 10); });
    var prev = null;
    return rows.filter(function (r) { return deadline[r.gameweek]; }).map(function (r) {
      var out = { snapshot_date: deadline[r.gameweek], gameweek: r.gameweek, squad_value: rn(r.team_value - r.bank, 1),
        bank: r.bank, team_value: r.team_value, value_change: prev == null ? 0 : rn(r.team_value - prev, 1),
        players_rising: 0, players_falling: 0 };
      prev = r.team_value;
      return out;
    });
  }

  // ---- transfers.py: ownership, suggestions, payload -----------------------------------
  function buildOwnership(S, shared, myPicks) {
    var mine = {}; myPicks.picks.forEach(function (pk) { mine[pk.element] = pk.multiplier; });
    var n = shared.sample_size, rows = [], seen = {};
    shared.ownership.forEach(function (r) {
      seen[r.player_id] = true;
      rows.push(Object.assign({}, r, { i_own: r.player_id in mine, my_multiplier: mine[r.player_id] || 0 }));
    });
    Object.keys(mine).map(Number).forEach(function (pid) {
      if (seen[pid]) return;
      var e = S.player(pid);
      rows.push({ player_id: pid, web_name: e.web_name, team: e.team, position: e.position, price_m: e.price_m,
        sample_size: n, owners: 0, ownership: 0, effective_ownership: 0, captain_share: 0, transfers_in: 0,
        transfers_out: 0, net_transfers: 0, net_transfers_share: 0,
        overall_ownership: rn((e.selected_by_percent || 0) / 100, 4), i_own: true, my_multiplier: mine[pid] || 0 });
    });
    return rows.sort(function (a, b) { return (b.effective_ownership - a.effective_ownership) || (b.owners - a.owners); });
  }
  function rankProbe(myRank) { var d = Math.max(500, Math.floor(myRank * 0.05)); return [Math.max(1, myRank - d), myRank + d]; }
  function ranksPerPoint(rows, myRank) {
    rows = rows.filter(function (r) { return r.rank && r.total != null; });
    if (!myRank || rows.length < 2) return null;
    var pr = rankProbe(myRank);
    var near = function (t) { return rows.reduce(function (b, r) { return !b || Math.abs(r.rank - t) < Math.abs(b.rank - t) ? r : b; }, null); };
    var a = near(pr[0]), b = near(pr[1]);
    var dRank = b.rank - a.rank, dPts = a.total - b.total;
    if (dRank <= 0 || dPts <= 0) return null;
    return rn(dRank / dPts, 1);
  }
  function rankPage(rank) { return Math.max(1, Math.floor((rank - 1) / PAGE_SIZE) + 1); }
  // project_points: expected points per player over the horizon
  function projection(S) {
    var proj = {}, H = S.horizon;
    var a0 = S.raw.ahead[String(H[0])];
    S.raw.players.id.forEach(function (id, k) {
      var p = S.players[id], per = {};
      var tot = 0;
      H.forEach(function (g) { var v = (S.raw.ahead[String(g)] || { expected_points: [] }).expected_points[k] || 0; per[g] = v; tot += v; });
      proj[id] = { player_id: id, web_name: p.web_name, team_id: p.team_id, position: p.position,
        fixtures: a0 ? a0.fixtures[k] : "", season_ppg: a0 ? a0.season_ppg[k] : 0, form: a0 ? a0.form[k] : 0,
        minutes_security: a0 ? a0.minutes_security[k] : 0, availability: a0 ? a0.availability[k] : 1,
        xp: r2(tot), xp_next: per[H[0]] || 0, per: per };
    });
    return proj;
  }
  function bestXiPoints(list) {
    var by = {};
    list.forEach(function (x) { (by[x[0]] = by[x[0]] || []).push(x[1]); });
    Object.keys(by).forEach(function (k) { by[k].sort(function (a, b) { return b - a; }); });
    var xi = [], rest = [];
    Object.keys(FORMATION_MIN).forEach(function (pos) {
      var got = by[pos] || [];
      xi = xi.concat(got.slice(0, FORMATION_MIN[pos]));
      if (pos !== "GKP") rest = rest.concat(got.slice(FORMATION_MIN[pos]));
    });
    rest.sort(function (a, b) { return b - a; });
    xi = xi.concat(rest.slice(0, 11 - xi.length));
    var bench = sum(list.map(function (x) { return x[1]; })) - sum(xi);
    return sum(xi) + BENCH_WEIGHT * bench;
  }
  function squadPoints(proj, squad, horizon) {
    var rows = squad.filter(function (s) { return proj[s]; }).map(function (s) { return proj[s]; });
    return sum(horizon.map(function (g) { return bestXiPoints(rows.map(function (r) { return [r.position, r.per[g]]; })); }));
  }
  function style(eoIn) { return eoIn >= SHIELD_EO ? "Shield" : (eoIn < DIFFERENTIAL_EO ? "Differential" : "Balanced"); }
  function ranksFor(points, rpp) { return rpp == null ? null : Math.round(points * rpp); }
  function pct(x) { return Math.round(x * 100) + "%"; }
  function suggest(S, proj, own, myPicks, sell, bank, ft, rpp, horizon, onlyIn, minGain, perOut) {
    minGain = minGain == null ? MIN_GAIN : minGain;
    perOut = perOut || MAX_PER_OUT;
    var eo = {}, ow = {}, net = {};
    own.forEach(function (r) { eo[r.player_id] = r.effective_ownership; ow[r.player_id] = r.ownership; net[r.player_id] = r.net_transfers_share; });
    var squad = myPicks.picks.map(function (pk) { return pk.element; });
    var inSquad = {}; squad.forEach(function (s) { inSquad[s] = true; });
    var club = {}; squad.forEach(function (s) { if (proj[s]) club[proj[s].team_id] = (club[proj[s].team_id] || 0) + 1; });
    var hit = ft >= 1 ? 0 : HIT_COST;
    var base = squadPoints(proj, squad, horizon);
    var pool = Object.keys(proj).map(Number).filter(function (id) {
      var p = proj[id]; return !inSquad[id] && p.availability > 0.5 && p.xp > 0 && (!onlyIn || onlyIn[id]);
    });
    var rows = [];
    squad.forEach(function (outId) {
      var o = proj[outId]; if (!o) return;
      var budget = rn(bank + (sell[outId] != null ? sell[outId] : S.player(outId).price_m), 1);
      var others = squad.filter(function (s) { return s !== outId; });
      var cands = pool.filter(function (id) {
        var c = proj[id];
        return c.position === o.position && S.player(id).price_m <= budget + 1e-9 &&
          (club[c.team_id] || 0) - (c.team_id === o.team_id ? 1 : 0) < 3 && c.xp - o.xp >= minGain;
      }).map(function (id) { return { id: id, gain: squadPoints(proj, others.concat([id]), horizon) - base }; })
        .filter(function (c) { return c.gain >= minGain; })
        .sort(function (a, b) { return b.gain - a.gain; }).slice(0, perOut);
      cands.forEach(function (cd) {
        var c = proj[cd.id], inId = cd.id, gain = r2(cd.gain);
        var eoIn = eo[inId] || 0, eoOut = eo[outId] || 0, netGain = r2(gain - hit);
        var reason = [pyFixed(c.xp, 1) + " vs " + pyFixed(o.xp, 1) + " expected pts over GW" + horizon[0] + "-" + horizon[horizon.length - 1]];
        if (gain < c.xp - o.xp - 0.5) reason.push("only part of that reaches my XI (bench cover)");
        if ((ow[inId] || 0) > 0) reason.push("top 10k: " + pct(ow[inId]) + " own, EO " + pct(eoIn));
        else reason.push("no one in the top-10k sample owns him");
        if (Math.abs(net[inId] || 0) >= 0.01) reason.push((net[inId] > 0 ? "bought" : "sold") + " by " + pct(Math.abs(net[inId])) + " of the top 10k last deadline");
        if (c.availability < 1) reason.push("injury doubt");
        var price = S.player(inId).price_m, sellP = sell[outId] != null ? sell[outId] : S.player(outId).price_m;
        rows.push({
          next_gameweek: S.nextGw, horizon_gws: horizon.length, out_player_id: outId, out_name: o.web_name,
          in_player_id: inId, in_name: c.web_name, position: c.position, in_team: S.player(inId).team,
          sell_price_m: sellP, buy_price_m: price, bank_after_m: rn(budget - price, 1),
          xp_out: r2(o.xp), xp_in: r2(c.xp), xp_gain: gain, hit_cost: hit, net_gain: netGain,
          ranks_per_point: rpp, expected_rank_change: ranksFor(netGain, rpp), eo_out: rn(eoOut, 3), eo_in: rn(eoIn, 3),
          own_in_top10k: rn(ow[inId] || 0, 3), own_in_overall: rn((S.player(inId).selected_by_percent || 0) / 100, 3),
          top10k_net_transfers_share: rn(net[inId] || 0, 3), risk_added_ranks: ranksFor(HAUL_POINTS * eoOut, rpp),
          risk_removed_ranks: ranksFor(HAUL_POINTS * eoIn, rpp), style: style(eoIn), fixtures_in: c.fixtures,
          reason: reason.join("; "),
        });
      });
    });
    rows.sort(function (a, b) { return (b.net_gain - a.net_gain) || (b.eo_in - a.eo_in); });
    var seen = {}, out = [];
    rows.forEach(function (r) { if (!seen[r.in_player_id]) { seen[r.in_player_id] = true; out.push(r); } });
    return out.slice(0, MAX_SUGGESTIONS).map(function (r, i) { return Object.assign({ rank: i + 1 }, r); });
  }
  function followTop10k(own, n) {
    var b = own.filter(function (r) { return !r.i_own && r.net_transfers > 0; })
      .sort(function (x, y) { return y.net_transfers - x.net_transfers; }).slice(0, n || 8);
    var set = {}; b.forEach(function (r) { set[r.player_id] = true; }); return set;
  }
  var BASE_COLS = ["player_id", "web_name", "team", "position", "price_m", "ownership", "effective_ownership",
    "captain_share", "overall_ownership", "i_own", "my_multiplier", "net_transfers_share", "transfers_in", "transfers_out"];
  function pick(r, cols) { var o = {}; cols.forEach(function (c) { o[c] = r[c]; }); return o; }
  function buildPayload(S, own, suggestions, follow, me, sampleSize, gameweek, horizon, rpp) {
    var moved = own.filter(function (r) { return r.sample_size > 0; });
    var bought = moved.filter(function (r) { return r.net_transfers > 0; }).sort(function (a, b) { return b.net_transfers - a.net_transfers; });
    var sold = moved.filter(function (r) { return r.net_transfers < 0; }).sort(function (a, b) { return a.net_transfers - b.net_transfers; });
    var els = Object.keys(S.players).map(function (k) { return S.players[k]; });
    var everyone = els.slice().sort(function (a, b) { return (b.transfers_in_event - b.transfers_out_event) - (a.transfers_in_event - a.transfers_out_event); });
    var ev = function (e) { return { player_id: e.id, web_name: e.web_name, team: e.team, net: e.transfers_in_event - e.transfers_out_event }; };
    var threats = own.filter(function (r) { return !r.i_own && r.effective_ownership >= THREAT_EO; })
      .map(function (r) { return Object.assign({}, r, { haul_cost_ranks: ranksFor(HAUL_POINTS * r.effective_ownership, rpp) }); });
    var mine = own.filter(function (r) { return r.i_own; })
      .map(function (r) { return Object.assign({}, r, { exposure: rn(r.my_multiplier - r.effective_ownership, 3) }); })
      .sort(function (a, b) { return b.exposure - a.exposure; });
    var best = suggestions[0], verdict;
    if (!best) verdict = "Roll the transfer: no swap in budget beats your squad by enough.";
    else if (best.net_gain < 1.0) verdict = "Probably roll: the best move (" + best.out_name + " → " + best.in_name + ") is only worth " + fmtSigned1(best.net_gain) + " pts over " + horizon.length + " gameweeks.";
    else verdict = best.out_name + " → " + best.in_name + ": " + fmtSigned1(best.net_gain) + " expected pts over GW" + horizon[0] + "-" + horizon[horizon.length - 1] +
      (best.expected_rank_change != null ? ", about " + fmtSignedInt(best.expected_rank_change) + " places" : "") +
      (best.hit_cost === 0 ? "" : " after a -4 hit") + ".";
    return {
      generated_at: new Date().toISOString(), sample_gameweek: gameweek, next_gameweek: S.nextGw, horizon: horizon,
      sample_size: sampleSize, top_n: TOP_N, haul_points: HAUL_POINTS,
      me: Object.assign({}, me, { ranks_per_point: rpp }), verdict: verdict,
      suggestions: suggestions, follow_top10k: follow,
      top10k_bought: bought.slice(0, 10).map(function (r) { return pick(r, BASE_COLS); }),
      top10k_sold: sold.slice(0, 10).map(function (r) { return pick(r, BASE_COLS); }),
      everyone_bought: everyone.slice(0, 8).map(ev).filter(function (r) { return r.net > 0; }),
      everyone_sold: everyone.slice().reverse().slice(0, 8).map(ev).filter(function (r) { return r.net < 0; }),
      top10k_ownership: own.slice(0, 25).map(function (r) { return pick(r, BASE_COLS); }),
      threats: threats.slice(0, 10).map(function (r) { return pick(r, BASE_COLS.concat(["haul_cost_ranks"])); }),
      my_exposure: mine.slice(0, 15).map(function (r) { return pick(r, BASE_COLS.concat(["exposure"])); }),
    };
  }

  // ---- plans.py: the visitor's side of the planner -------------------------------------
  function bestXiIds(ids, proj) {
    var rows = ids.filter(function (id) { return proj[id]; }).map(function (id) { return [id, proj[id].position, proj[id].xp_next]; })
      .sort(function (a, b) { return b[2] - a[2]; });
    var need = { GKP: 1, DEF: 3, MID: 2, FWD: 1 }, xi = [];
    Object.keys(need).forEach(function (pos) { xi = xi.concat(rows.filter(function (r) { return r[1] === pos; }).slice(0, need[pos])); });
    var rest = rows.filter(function (r) { return xi.indexOf(r) < 0 && r[1] !== "GKP"; });
    xi = xi.concat(rest.slice(0, 11 - xi.length));
    return xi.map(function (r) { return r[0]; });
  }
  function planner(S, sp, own, proj, mySquad, rpp, haul) {
    if (!sp) return null;
    var n = sp.n, ownBy = {};
    own.forEach(function (r) { ownBy[r.player_id] = r; });
    var mineSet = {}; mySquad.forEach(function (id) { mineSet[id] = true; });
    var xeo = [];
    if (n && sp.sim.length) {
      var myXi = bestXiIds(mySquad, proj);
      var myCap = myXi.reduce(function (b, id) { return b == null || proj[id].xp_next > proj[b].xp_next ? id : b; }, null);
      var myMult = {}; mySquad.forEach(function (id) { myMult[id] = myXi.indexOf(id) >= 0 ? (id === myCap ? 2 : 1) : 0; });
      var sim = {}; sp.sim.forEach(function (r) { sim[r.player_id] = r; });
      var ids = {}; sp.sim.forEach(function (r) { ids[r.player_id] = true; }); mySquad.forEach(function (id) { ids[id] = true; });
      Object.keys(ids).map(Number).forEach(function (pid) {
        var r = sim[pid] || { own: 0, start: 0, cap: 0, in: 0, out: 0 };
        var xp = proj[pid] ? proj[pid].xp_next : 0, e = S.player(pid), x = (r.start + r.cap) / n, mine = myMult[pid] || 0;
        xeo.push({
          gameweek: S.nextGw, player_id: pid, web_name: e.web_name, team: e.team, position: e.position, price_m: e.price_m,
          xp_next: r2(xp), own_now: ownBy[pid] ? ownBy[pid].ownership : 0, eo_now: ownBy[pid] ? ownBy[pid].effective_ownership : 0,
          predicted_in: rn(r.in / n, 4), predicted_out: rn(r.out / n, 4), xown: rn(r.own / n, 4), xstart: rn(r.start / n, 4),
          xcaptain: rn(r.cap / n, 4), xeo: rn(x, 4), fpl_net_this_week: e.transfers_in_event - e.transfers_out_event,
          my_multiplier: mine, exposure_pts: r2((mine - x) * xp),
          haul_risk_ranks: rpp == null ? null : Math.round(haul * Math.max(0, x - mine) * rpp), i_own: !!mineSet[pid],
        });
      });
      xeo.sort(function (a, b) { return b.xeo - a.xeo; });
    }
    var cols = ["player_id", "web_name", "team", "position", "xp_next", "own_now", "xown", "xcaptain", "xeo", "eo_now",
      "predicted_in", "predicted_out", "my_multiplier", "exposure_pts", "haul_risk_ranks", "fpl_net_this_week"];
    var edgePts = sum(xeo.map(function (r) { return r.exposure_pts; }));
    var threats = xeo.filter(function (r) { return r.my_multiplier < r.xeo && r.xp_next > 0; })
      .map(function (r) { return Object.assign({}, r, { expected_loss: (r.xeo - r.my_multiplier) * r.xp_next }); })
      .sort(function (a, b) { return b.expected_loss - a.expected_loss; });
    var myTeams = {}; mySquad.forEach(function (id) { myTeams[S.player(id).team_id] = true; });
    var ownSet = {}; own.forEach(function (r) { if (r.i_own) ownSet[r.player_id] = true; });
    var addOwn = function (rows) { return (rows || []).map(function (r) { return Object.assign({}, r, { i_own: !!mineSet[r.player_id] }); }); };
    return {
      next_gameweek: S.nextGw, method: sp.method,
      gw_trend: Object.assign({}, sp.gw_trend, { risers: addOwn(sp.gw_trend.risers), fallers: addOwn(sp.gw_trend.fallers) }),
      daily_trend: sp.daily_trend,
      xeo: xeo.slice(0, 25).map(function (r) { return pick(r, cols); }),
      threats: threats.slice(0, 10).map(function (r) { return pick(r, cols); }),
      expected_edge_pts: r2(edgePts), expected_edge_ranks: rpp == null ? null : Math.round(edgePts * rpp),
      predicted_buys: xeo.filter(function (r) { return r.predicted_in > 0; }).sort(function (a, b) { return b.predicted_in - a.predicted_in; }).slice(0, 10).map(function (r) { return pick(r, cols); }),
      predicted_sells: xeo.filter(function (r) { return r.predicted_out > 0; }).sort(function (a, b) { return b.predicted_out - a.predicted_out; }).slice(0, 10).map(function (r) { return pick(r, cols); }),
      predicted_pairs: sp.predicted_pairs,
      fixture_swings: (sp.fixture_swings || []).map(function (r) { return Object.assign({}, r, { i_own: !!myTeams[r.team_id] }); }),
      summary: sp.summary,
    };
  }

  // ---- rivals.py ------------------------------------------------------------------------
  function classicLeagues(entry) {
    return ((entry.leagues || {}).classic || []).map(function (lg) {
      return { id: lg.id, name: lg.name, private: lg.league_type === "x", rank: lg.entry_rank, size: lg.rank_count };
    });
  }
  function defaultLeagueIds(entry) {
    var leagues = classicLeagues(entry), priv = leagues.filter(function (l) { return l.private; });
    var pool = priv.length ? priv : leagues;
    if (!pool.length) return [];
    return [pool.reduce(function (b, l) { return !b || (l.size || 1e9) < (b.size || 1e9) ? l : b; }, null).id];
  }
  function fetchLeague(leagueId, myId, gw) {
    return fpl("leagues-classic/" + leagueId + "/standings/?page_standings=1").then(function (st) {
      var all = st.standings.results, members = all.slice(0, MAX_MEMBERS);
      if (!members.some(function (m) { return m.entry === myId; })) {
        var mine = all.filter(function (m) { return m.entry === myId; })[0];
        if (mine) members.push(mine);
      }
      var ids = members.map(function (m) { return m.entry; });
      return Promise.all([
        parallel(ids, function (e) { return fpl("entry/" + e + "/history/"); }),
        parallel(ids, function (e) { return fpl("entry/" + e + "/event/" + gw + "/picks/"); }),
      ]).then(function (res) {
        var histories = {}, picks = {};
        ids.forEach(function (e, i) { histories[e] = res[0][i] || { current: [], chips: [] }; picks[e] = res[1][i]; });
        return { league: st.league, members: members, histories: histories, picks: picks };
      });
    });
  }
  function leagueGw(raw, myId) {
    var lid = raw.league.id, rows = [], live = {};
    raw.members.forEach(function (m) { live[m.entry] = m.total; });
    Object.keys(raw.histories).forEach(function (eid) {
      var hist = raw.histories[eid], chips = {};
      (hist.chips || []).forEach(function (c) { chips[c.event] = c.name; });
      var cur = hist.current || [];
      cur.forEach(function (gw, i) {
        var cost = gw.event_transfers_cost || 0, lv = live[Number(eid)];
        if (i === cur.length - 1 && lv != null && lv !== gw.total_points) {
          var prev = i ? cur[i - 1].total_points : 0;
          gw = Object.assign({}, gw, { total_points: lv, points: lv - prev + cost });
        }
        rows.push({ league_id: lid, entry_id: Number(eid), gameweek: gw.event, points: gw.points, transfer_cost: cost,
          net_points: gw.points - cost, total_points: gw.total_points, points_on_bench: gw.points_on_bench || 0,
          overall_rank: gw.overall_rank, chip: chips[gw.event] || "" });
      });
    });
    var byGw = {};
    rows.forEach(function (r) { (byGw[r.gameweek] = byGw[r.gameweek] || []).push(r); });
    Object.keys(byGw).forEach(function (g) {
      byGw[g].forEach(function (r) { r.league_rank = 1 + byGw[g].filter(function (o) { return o.total_points > r.total_points; }).length; });
    });
    var mine = {}; rows.forEach(function (r) { if (r.entry_id === myId) mine[r.gameweek] = r.total_points; });
    rows.forEach(function (r) { r.gap_to_me = mine[r.gameweek] != null ? mine[r.gameweek] - r.total_points : null; });
    return rows;
  }
  function squadOf(p) { var o = {}; if (p) p.picks.forEach(function (pk) { o[pk.element] = pk; }); return o; }
  function headToHead(myPicks, theirPicks, players) {
    var mine = squadOf(myPicks), theirs = squadOf(theirPicks);
    function row(pid, pk) {
      var p = players(pid);
      return { player_id: Number(pid), name: p.name, team: p.team, starter: pk.position <= 11, captain: !!pk.is_captain,
        gw_points: p.gw_points, counted: p.gw_points * pk.multiplier, season_points: p.season_points };
    }
    var mineOnly = Object.keys(mine).filter(function (pid) { return !theirs[pid]; }).map(function (pid) { return row(pid, mine[pid]); });
    var theirsOnly = Object.keys(theirs).filter(function (pid) { return !mine[pid]; }).map(function (pid) { return row(pid, theirs[pid]); });
    var capSwing = [];
    Object.keys(mine).filter(function (pid) { return theirs[pid]; }).forEach(function (pid) {
      if (mine[pid].multiplier !== theirs[pid].multiplier) {
        var p = players(pid);
        capSwing.push({ name: p.name, my_multiplier: mine[pid].multiplier, their_multiplier: theirs[pid].multiplier,
          swing: p.gw_points * (mine[pid].multiplier - theirs[pid].multiplier) });
      }
    });
    var key = function (a, b) { return (a.starter === b.starter ? 0 : (a.starter ? -1 : 1)) || (b.season_points - a.season_points); };
    return {
      mine_only: mineOnly.sort(key), theirs_only: theirsOnly.sort(key), multiplier_diffs: capSwing,
      shared: Object.keys(mine).filter(function (pid) { return theirs[pid]; }).length,
      gw_swing: sum(mineOnly.map(function (r) { return r.counted; })) - sum(theirsOnly.map(function (r) { return r.counted; })) + sum(capSwing.map(function (c) { return c.swing; })),
    };
  }
  function leaguePayload(S, raw, myId, gw, rows) {
    var players = function (pid) {
      var e = S.players[pid];
      return e ? { name: e.web_name, team: e.team, season_points: e.total_points, gw_points: S.live(gw, Number(pid)).pts }
        : { name: String(pid), team: "", season_points: 0, gw_points: 0 };
    };
    var picks = raw.picks, myPicks = picks[myId];
    var lastGw = rows.length ? Math.max.apply(null, rows.map(function (r) { return r.gameweek; })) : null;
    var latest = {}; rows.forEach(function (r) { if (r.gameweek === lastGw) latest[r.entry_id] = r; });
    var members = raw.members.slice().sort(function (a, b) { return a.rank - b.rank; }).map(function (m) {
      var h = latest[m.entry];
      var capId = ((picks[m.entry] || {}).picks || []).filter(function (pk) { return pk.is_captain; }).map(function (pk) { return pk.element; })[0];
      return { entry_id: m.entry, entry_name: m.entry_name, manager_name: m.player_name, is_me: m.entry === myId,
        rank: m.rank, last_rank: m.last_rank, total: m.total, gw_points: m.event_total,
        gap_to_me: h && h.gap_to_me != null ? h.gap_to_me : null, transfer_cost: h ? h.transfer_cost : null,
        chip: h ? h.chip : "", captain: capId ? players(capId).name : null,
        head_to_head: m.entry === myId ? null : headToHead(myPicks, picks[m.entry], players) };
    });
    var gws = {}; rows.forEach(function (r) { gws[r.gameweek] = true; });
    gws = Object.keys(gws).map(Number).sort(function (a, b) { return a - b; });
    var trend = {};
    rows.forEach(function (r) { (trend[r.entry_id] = trend[r.entry_id] || {})[r.gameweek] = r.league_rank; });
    var trendOut = {};
    Object.keys(trend).forEach(function (eid) { trendOut[eid] = gws.map(function (g) { return trend[eid][g] != null ? trend[eid][g] : null; }); });
    // league ownership
    var n = 0, cnt = {}, caps = {};
    Object.keys(picks).forEach(function (eid) {
      var p = picks[eid]; if (!p) return; n++;
      p.picks.forEach(function (pk) { cnt[pk.element] = (cnt[pk.element] || 0) + 1; if (pk.is_captain) caps[pk.element] = (caps[pk.element] || 0) + 1; });
    });
    var mineSq = squadOf(myPicks);
    var own = Object.keys(cnt).map(function (pid) {
      var p = players(pid);
      return { player_id: Number(pid), name: p.name, team: p.team, owners: cnt[pid], share: rn(cnt[pid] / n, 3),
        captained_by: caps[pid] || 0, i_own: !!mineSq[pid], season_points: p.season_points, gw_points: p.gw_points };
    }).sort(function (a, b) { return (b.owners - a.owners) || (b.season_points - a.season_points); });
    var me = members.filter(function (m) { return m.is_me; })[0];
    return {
      league_id: raw.league.id, league_name: raw.league.name, size: members.length, my_rank: me ? me.rank : null,
      members: members, gameweeks: gws, rank_trend: trendOut,
      my_unique_players: own.filter(function (r) { return r.i_own && r.owners <= UNIQUE_MAX_OWNERS && n > 2; }),
      template_players_i_miss: own.filter(function (r) { return !r.i_own && r.share >= TEMPLATE_MIN_SHARE; }),
      league_captains: own.filter(function (r) { return r.captained_by; }).map(function (r) { return { name: r.name, count: r.captained_by }; })
        .sort(function (a, b) { return b.count - a.count; }),
    };
  }
  function rivals(S, entry, myId, gw) {
    var ids = defaultLeagueIds(entry);
    return Promise.all(ids.map(function (lid) {
      return fetchLeague(lid, myId, gw).then(function (raw) { return leaguePayload(S, raw, myId, gw, leagueGw(raw, myId)); })
        .catch(function (e) { console.info("League " + lid + ":", e.message); return null; });
    })).then(function (leagues) {
      return { generated_at: new Date().toISOString(), entry_id: myId, current_gameweek: gw,
        available_leagues: classicLeagues(entry), leagues: leagues.filter(Boolean) };
    });
  }

  // ---- orchestration ------------------------------------------------------------------------
  // Returns {entry, dashboard: Promise, transfers: Promise, rivals: Promise}
  function run(entryId, sharedUrl, onProgress) {
    var say = onProgress || function () {};
    entryId = Number(entryId);
    say("Reading your team from the FPL site…");
    return Promise.all([fetchJson(sharedUrl + "?t=" + Date.now(), 30000), fpl("entry/" + entryId + "/"), fpl("entry/" + entryId + "/history/")])
      .then(function (res) {
        var S = new Shared(res[0]), entry = res[1], history = res[2];
        var current = entry.current_event;
        if (!current) { var e = new Error("This team hasn't played a gameweek yet."); e.friendly = true; throw e; }
        var gws = (history.current || []).map(function (h) { return h.event; });
        say("Reading your " + gws.length + " gameweeks of picks…");
        return Promise.all([
          parallel(gws, function (g) { return fpl("entry/" + entryId + "/event/" + g + "/picks/"); }),
          fpl("entry/" + entryId + "/transfers/").catch(function () { return []; }),
        ]).then(function (r) {
          var picksByGw = {};
          gws.forEach(function (g, i) { if (r[0][i]) picksByGw[g] = r[0][i]; });
          var entryPicks = picksByGw[current];
          if (!entryPicks) throw new Error("Couldn't read this gameweek's team");
          return build(S, entryId, entry, history, picksByGw, entryPicks, r[1] || [], current, say);
        });
      });
  }

  function build(S, entryId, entry, history, picksByGw, entryPicks, transfers, current, say) {
    say("Working out your captain, line-up and transfers…");
    var rows = historyRows(history, entry);
    var nxt = nextSquad(S, entryPicks, transfers, current);
    var ft = freeTransfersEstimate(history, S.nextGw);
    var squadIds = nxt.picks.picks.map(function (p) { return p.element; });
    var bench = nxt.picks.picks.filter(function (p) { return p.position > 11; }).map(function (p) { return p.element; });
    var xi = nxt.picks.picks.filter(function (p) { return p.position <= 11; }).map(function (p) { return p.element; });
    var common = S.raw.common || {};
    var dashboard = {
      generated_at: S.raw.generated_at, is_demo: false, entry_id: entryId, current_gameweek: current,
      summary: seasonSummary(entry, rows),
      rank_trend: rows.map(function (r) { return { gameweek: r.gameweek, points: r.points, total_points: r.total_points, overall_rank: r.overall_rank, bench_points: r.bench_points }; }),
      bench_waste: rows.reduce(function (acc, r) { var c = (acc.length ? acc[acc.length - 1].cumulative_bench_points : 0) + r.bench_points; acc.push({ gameweek: r.gameweek, bench_points: r.bench_points, cumulative_bench_points: c }); return acc; }, []),
      current_squad: currentSquad(S, entryPicks),
      value_picks_overall: common.value_picks_overall || [], value_picks_by_position: common.value_picks_by_position || {},
      differentials: common.differentials || [], injury_watch: common.injury_watch || [],
      value_history: valueHistory(S, rows), squad_price_moves: [],
      next_squad: nextSquadSection(S, entryPicks, nxt, transfers, ft, current),
      captain_picker: captainPicker(S, squadIds, bench, picksByGw),
      lineup_decider: lineupDecider(S, squadIds, xi, picksByGw, history),
    };

    // transfers.json (needs the table around the visitor's rank)
    var t10 = S.raw.top10k;
    var transfersP;
    if (!t10 || !t10.sample_size || !S.horizon.length) {
      transfersP = Promise.resolve({ sample_size: 0 });
    } else {
      var myRank = entry.summary_overall_rank;
      var pages = [];
      if (myRank) rankProbe(myRank).forEach(function (r) { var p = rankPage(r); if (pages.indexOf(p) < 0) pages.push(p); });
      transfersP = parallel(pages, function (p) { return fpl("leagues-classic/" + OVERALL_LEAGUE_ID + "/standings/?page_standings=" + p); })
        .then(function (res) {
          var around = [];
          res.forEach(function (p) { if (p) around = around.concat(p.standings.results); });
          var rpp = ranksPerPoint(around, myRank);
          var own = buildOwnership(S, t10, nxt.picks);
          var proj = projection(S);
          var sell = sellingPrices(S, entryPicks, transfers);
          nxt.applied.forEach(function (a) { sell[a.in_id] = a.buy_m; });
          var bank = ((nxt.picks.entry_history || {}).bank || 0) / 10;
          var ftLeft = Math.max(0, ft - nxt.applied.length);
          var sugg = suggest(S, proj, own, nxt.picks, sell, bank, ftLeft, rpp, S.horizon);
          var follow = suggest(S, proj, own, nxt.picks, sell, bank, ftLeft, rpp, S.horizon, followTop10k(own), -Infinity, 99)
            .map(function (r, i) { r.rank = i + 1; return r; });
          var me = { overall_rank: myRank, total_points: entry.summary_overall_points, bank_m: bank, free_transfers: ftLeft };
          var payload = buildPayload(S, own, sugg, follow, me, t10.sample_size, t10.sample_gameweek, S.horizon, rpp);
          payload.planner = planner(S, t10.planner, own, proj, squadIds, rpp, t10.haul_points || HAUL_POINTS);
          return payload;
        });
    }
    var rivalsP = rivals(S, entry, entryId, current);
    return { entry: entry, dashboard: dashboard, transfers: transfersP, rivals: rivalsP };
  }

  global.FriendEngine = {
    run: run,
    // exposed for tests
    _: { pickLineup: pickLineup, autoSubs: autoSubs, bestXiPoints: bestXiPoints, freeTransfersEstimate: freeTransfersEstimate,
      ranksPerPoint: ranksPerPoint, captainReason: captainReason },
  };
})(window);
