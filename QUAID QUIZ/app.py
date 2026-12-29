from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

from flask import Flask, jsonify, render_template, request

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("QUIZ_DB", BASE_DIR / "quaid_quiz.sqlite3"))
app = Flask(__name__)

def connect():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db():
    with connect() as con:
        already_initialized = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_state'"
        ).fetchone() is not None
        con.executescript("""
        CREATE TABLE IF NOT EXISTS teams (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, pool TEXT NOT NULL,
          round_no INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1,
          score INTEGER NOT NULL DEFAULT 0, seed_order INTEGER NOT NULL, source_team_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS event_state (
          id INTEGER PRIMARY KEY CHECK(id=1), round_no INTEGER NOT NULL DEFAULT 1,
          pool TEXT NOT NULL DEFAULT 'A', title TEXT NOT NULL DEFAULT 'Quaid-i-Azam Quiz'
        );
        CREATE TABLE IF NOT EXISTS answer_marks (
          team_id INTEGER NOT NULL, position INTEGER NOT NULL,
          result TEXT CHECK(result IN ('correct','incorrect') OR result IS NULL),
          PRIMARY KEY(team_id,position), FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS view_state (
          id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL DEFAULT 'board', team_id INTEGER, pool_filter TEXT, results_round INTEGER
        );
        CREATE TABLE IF NOT EXISTS pools (code TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS tie_state (
          id INTEGER PRIMARY KEY CHECK(id=1), active INTEGER NOT NULL DEFAULT 0,
          round_no INTEGER, pool TEXT, cutoff_score INTEGER, needed INTEGER,
          question_no INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS tie_entries (
          team_id INTEGER PRIMARY KEY, status TEXT NOT NULL DEFAULT 'active', result TEXT
            CHECK(result IN ('correct','incorrect') OR result IS NULL),
          FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS tie_resolutions (
          round_no INTEGER NOT NULL, pool TEXT NOT NULL, cutoff_score INTEGER NOT NULL,
          needed INTEGER NOT NULL, PRIMARY KEY(round_no,pool,cutoff_score)
        );
        CREATE TABLE IF NOT EXISTS tie_winners (
          round_no INTEGER NOT NULL, pool TEXT NOT NULL, cutoff_score INTEGER NOT NULL,
          team_id INTEGER NOT NULL, PRIMARY KEY(round_no,pool,cutoff_score,team_id),
          FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS question_timers (
          team_id INTEGER NOT NULL, position INTEGER NOT NULL,
          status TEXT NOT NULL, duration REAL NOT NULL, started_at REAL,
          ends_at REAL, remaining REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
          PRIMARY KEY(team_id,position), FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE CASCADE
        );
        INSERT OR IGNORE INTO event_state(id) VALUES(1);
        INSERT OR IGNORE INTO view_state(id,mode) VALUES(1,'board');
        INSERT OR IGNORE INTO tie_state(id,active) VALUES(1,0);
        INSERT OR IGNORE INTO pools(code) VALUES('A'),('B');
        """)
        state_columns = {row["name"] for row in con.execute("PRAGMA table_info(event_state)")}
        if "qualify_per_pool" not in state_columns:
            con.execute("ALTER TABLE event_state ADD COLUMN qualify_per_pool INTEGER NOT NULL DEFAULT 2")
        if "answer_point_value" not in state_columns:
            con.execute("ALTER TABLE event_state ADD COLUMN answer_point_value INTEGER NOT NULL DEFAULT 10")
            con.execute("""UPDATE teams SET score=score+9*(SELECT COUNT(*) FROM answer_marks
                WHERE answer_marks.team_id=teams.id AND answer_marks.result='correct')""")
        view_columns = {row["name"] for row in con.execute("PRAGMA table_info(view_state)")}
        if "pool_filter" not in view_columns:
            con.execute("ALTER TABLE view_state ADD COLUMN pool_filter TEXT")
        if "results_round" not in view_columns:
            con.execute("ALTER TABLE view_state ADD COLUMN results_round INTEGER")
        team_columns = {row["name"] for row in con.execute("PRAGMA table_info(teams)")}
        if "source_team_id" not in team_columns:
            con.execute("ALTER TABLE teams ADD COLUMN source_team_id INTEGER")
        if not already_initialized and con.execute("SELECT COUNT(*) FROM teams").fetchone()[0] == 0:
            for pool in ("A", "B"):
                for n in range(1, 8):
                    con.execute("INSERT INTO teams(name,pool,round_no,seed_order) VALUES(?,?,1,?)", (f"Pool {pool} Team {n}", pool, n))
        con.execute("INSERT OR IGNORE INTO pools(code) SELECT DISTINCT pool FROM teams WHERE round_no=1")
        for row in con.execute("SELECT id FROM teams"):
            for pos in range(1, 6):
                con.execute("INSERT OR IGNORE INTO answer_marks(team_id,position,result) VALUES(?,?,NULL)", (row["id"], pos))


def make_snapshot():
    with connect() as con:
        state = dict(con.execute("SELECT * FROM event_state WHERE id=1").fetchone())
        teams = [dict(r) for r in con.execute("SELECT * FROM teams ORDER BY round_no,pool,seed_order,name")]
        view = dict(con.execute("SELECT * FROM view_state WHERE id=1").fetchone())
        marks = [dict(r) for r in con.execute("SELECT team_id,position,result FROM answer_marks")]
        pools = [r["code"] for r in con.execute("SELECT code FROM pools ORDER BY code")]
        tie_winners = [dict(r) for r in con.execute("SELECT team_id,round_no,pool FROM tie_winners")]
        qualifiers = {
            1: [r["source_team_id"] for r in con.execute("SELECT source_team_id FROM teams WHERE round_no=2 AND source_team_id IS NOT NULL")],
            2: [r["source_team_id"] for r in con.execute("SELECT source_team_id FROM teams WHERE round_no=3 AND source_team_id IS NOT NULL")],
        }
        tie = dict(con.execute("SELECT * FROM tie_state WHERE id=1").fetchone())
        tie_entries = [dict(r) for r in con.execute("SELECT e.team_id,e.status,e.result,t.name,t.score,t.seed_order FROM tie_entries e JOIN teams t ON t.id=e.team_id ORDER BY t.seed_order,t.name")]
        finalists = [dict(r) for r in con.execute("SELECT id,name,score,seed_order FROM teams WHERE round_no=3 AND active=1 ORDER BY score DESC,seed_order")]
        winner = None
        final_tie_winners = [r["team_id"] for r in con.execute("SELECT team_id FROM tie_winners WHERE round_no=3")]
        if final_tie_winners:
            winner = next((t for t in finalists if t["id"] in final_tie_winners), None)
        elif len(finalists) >= 2 and finalists[0]["score"] > finalists[1]["score"]:
            winner = finalists[0]
        podium = None
        if len(finalists) >= 2 and winner:
            runner_up = next((t for t in finalists if t["id"] != winner["id"]), None)
            third = third_place_candidates(con)
            third_winner = con.execute("SELECT team_id FROM tie_winners WHERE round_no=2 AND pool='THIRD' LIMIT 1").fetchone()
            if third_winner:
                third = [t for t in third if t["id"] == third_winner["team_id"]]
                for team in third:
                    team["tie_break_winner"] = True
            podium = {"winner": winner, "runner_up": runner_up, "third": third}
        now = time.time()
        timers = []
        for row in con.execute("SELECT * FROM question_timers"):
            timer = dict(row)
            if timer["status"] == "running":
                timer["remaining"] = max(0, timer["ends_at"] - now)
                if timer["remaining"] <= 0:
                    timer["status"] = "expired"
            timers.append(timer)
        return {"state": state, "teams": teams, "view": view, "marks": marks, "pools": pools, "tie": tie, "tie_entries": tie_entries, "tie_winners": tie_winners, "timers": timers, "server_time": now, "winner": winner, "podium": podium, "qualifiers": qualifiers}


def begin_tie(con, round_no, pool, cutoff_score, needed, tied_teams):
    con.execute("DELETE FROM tie_entries")
    con.executemany("INSERT INTO tie_entries(team_id,status,result) VALUES(?,'active',NULL)", [(team["id"],) for team in tied_teams])
    con.execute("UPDATE tie_state SET active=1,round_no=?,pool=?,cutoff_score=?,needed=?,question_no=1 WHERE id=1", (round_no, pool, cutoff_score, needed))
    con.execute("UPDATE view_state SET mode='tie',team_id=NULL,pool_filter=NULL WHERE id=1")


def clear_tie_resolution(con, round_no, pool=None):
    if pool is None:
        con.execute("DELETE FROM tie_winners WHERE round_no=?", (round_no,))
        con.execute("DELETE FROM tie_resolutions WHERE round_no=?", (round_no,))
    else:
        con.execute("DELETE FROM tie_winners WHERE round_no=? AND pool=?", (round_no, pool))
        con.execute("DELETE FROM tie_resolutions WHERE round_no=? AND pool=?", (round_no, pool))
    con.execute("UPDATE view_state SET mode='board',team_id=NULL,pool_filter=NULL WHERE id=1 AND mode='tie'")


def choose_qualifiers(con, round_no, pool, ordered, count):
    if len(ordered) < count:
        return "error", []
    cutoff = ordered[count - 1]["score"]
    above = [team for team in ordered if team["score"] > cutoff]
    tied = [team for team in ordered if team["score"] == cutoff]
    needed = count - len(above)
    if len(tied) <= needed:
        return "ok", ordered[:count]
    resolution = con.execute(
        "SELECT needed FROM tie_resolutions WHERE round_no=? AND pool=? AND cutoff_score=?",
        (round_no, pool, cutoff),
    ).fetchone()
    if resolution and resolution["needed"] == needed:
        winner_ids = [r["team_id"] for r in con.execute(
            "SELECT team_id FROM tie_winners WHERE round_no=? AND pool=? AND cutoff_score=?",
            (round_no, pool, cutoff),
        )]
        tied_ids = {team["id"] for team in tied}
        if len(winner_ids) == needed and all(team_id in tied_ids for team_id in winner_ids):
            selected = above + [team for team in tied if team["id"] in set(winner_ids)]
            return "ok", selected
    begin_tie(con, round_no, pool, cutoff, needed, tied)
    return "tie", []


def start_tie_at_cutoff(con, round_no, pool):
    if round_no == 1:
        count = con.execute("SELECT qualify_per_pool FROM event_state WHERE id=1").fetchone()[0]
    else:
        count = 1 if round_no == 3 else 2
    rows = con.execute(
        "SELECT * FROM teams WHERE active=1 AND round_no=? AND pool=? ORDER BY score DESC,seed_order",
        (round_no, pool),
    ).fetchall()
    if len(rows) < count:
        return "Not enough teams in this round to start a tie-break."
    cutoff = rows[count - 1]["score"]
    above = sum(1 for row in rows if row["score"] > cutoff)
    tied = [row for row in rows if row["score"] == cutoff]
    needed = count - above
    if len(tied) <= needed:
        return "There is no unresolved tie at this round's advancement cutoff."
    resolved = con.execute(
        "SELECT 1 FROM tie_resolutions WHERE round_no=? AND pool=? AND cutoff_score=?",
        (round_no, pool, cutoff),
    ).fetchone()
    if resolved:
        return "This cutoff tie-break has already been resolved."
    begin_tie(con, round_no, pool, cutoff, needed, tied)
    return None


def third_place_candidates(con):
    finalist_sources = {r["source_team_id"] for r in con.execute("SELECT source_team_id FROM teams WHERE round_no=3") if r["source_team_id"]}
    finalists = [r["name"] for r in con.execute("SELECT name FROM teams WHERE round_no=3")]
    semis = [dict(r) for r in con.execute("SELECT id,name,score,seed_order FROM teams WHERE round_no=2") if r["id"] not in finalist_sources]
    if not finalist_sources:
        semis = [t for t in semis if t["name"] not in finalists]
    if not semis:
        return []
    semis.sort(key=lambda t: (-t["score"], t["seed_order"]))
    score = semis[0]["score"]
    return [team for team in semis if team["score"] == score]


@app.get("/")
def home():
    return render_template("control.html")


@app.get("/control")
def control():
    return render_template("control.html")


@app.get("/display")
def display():
    return render_template("display.html")


@app.get("/api/state")
def api_state():
    return jsonify(make_snapshot())


@app.post("/api/title")
def set_title():
    title = (request.json or {}).get("title", "").strip()[:100]
    with connect() as con:
        con.execute("UPDATE event_state SET title=? WHERE id=1", (title or "Quaid-i-Azam Quiz",))
    return jsonify(make_snapshot())


@app.post("/api/score")
def score():
    data = request.json or {}
    team_id, delta = int(data.get("team_id", 0)), int(data.get("delta", 0))
    if delta not in (-10, 10):
        return jsonify(error="Invalid score adjustment."), 400
    with connect() as con:
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Finish the active tie-break before changing round scores."), 409
        team = con.execute("SELECT round_no,pool FROM teams WHERE id=? AND active=1", (team_id,)).fetchone()
        if team:
            clear_tie_resolution(con, team["round_no"], team["pool"])
        con.execute("UPDATE teams SET score=MAX(0,score+?) WHERE id=? AND active=1", (delta, team_id))
    return jsonify(make_snapshot())


@app.post("/api/team")
def edit_team():
    data = request.json or {}
    team_id, name = int(data.get("team_id", 0)), str(data.get("name", "")).strip()[:80]
    if not name:
        return jsonify(error="Team name cannot be empty."), 400
    with connect() as con:
        updated = con.execute("UPDATE teams SET name=? WHERE id=?", (name, team_id))
        if updated.rowcount != 1:
            return jsonify(error="Team not found. Refresh the page and try again."), 404
    return jsonify(make_snapshot())


@app.post("/api/team/add")
def add_team():
    data = request.json or {}
    name = str(data.get("name", "")).strip()[:80]
    pool = str(data.get("pool", "")).strip().upper()
    if not name:
        return jsonify(error="Enter a team name."), 400
    with connect() as con:
        state = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()
        if state["round_no"] != 1:
            return jsonify(error="Teams can only be added during Round 1."), 409
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Finish the active tie-break before adding teams."), 409
        if not con.execute("SELECT 1 FROM pools WHERE code=?", (pool,)).fetchone():
            return jsonify(error="Choose an available pool."), 400
        next_seed = con.execute(
            "SELECT COALESCE(MAX(seed_order),0)+1 FROM teams WHERE round_no=1 AND pool=?", (pool,)
        ).fetchone()[0]
        cur = con.execute(
            "INSERT INTO teams(name,pool,round_no,active,score,seed_order) VALUES(?,?,1,1,0,?)",
            (name, pool, next_seed),
        )
        team_id = cur.lastrowid
        clear_tie_resolution(con, 1, pool)
        con.executemany("INSERT INTO answer_marks(team_id,position,result) VALUES(?,?,NULL)", [(team_id, pos) for pos in range(1, 6)])
    return jsonify(make_snapshot())


@app.post("/api/pool/add")
def add_pool():
    with connect() as con:
        current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
        if current_round != 1:
            return jsonify(error="Pools can only be added during Round 1."), 409
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Finish the active tie-break before changing pools."), 409
        existing = [row["code"] for row in con.execute("SELECT code FROM pools ORDER BY code")]
        code = "A"
        while code in existing and code <= "Z":
            code = chr(ord(code) + 1)
        if code > "Z":
            return jsonify(error="The maximum of 26 pools has been reached."), 400
        con.execute("INSERT INTO pools(code) VALUES(?)", (code,))
    return jsonify(make_snapshot())


@app.post("/api/pool/remove")
def remove_pool():
    data = request.json or {}
    code = str(data.get("pool", "")).strip().upper()
    with connect() as con:
        current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
        if current_round != 1:
            return jsonify(error="Pools can only be removed during Round 1."), 409
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Finish the active tie-break before changing pools."), 409
        pool_count = con.execute("SELECT COUNT(*) FROM pools").fetchone()[0]
        if pool_count <= 1:
            return jsonify(error="At least one pool must remain."), 400
        if not con.execute("SELECT 1 FROM pools WHERE code=?", (code,)).fetchone():
            return jsonify(error="Pool not found. Refresh and try again."), 404
        has_legacy_questions = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='questions'"
        ).fetchone()
        if has_legacy_questions:
            con.execute("DELETE FROM questions WHERE team_id IN (SELECT id FROM teams WHERE round_no=1 AND pool=?)", (code,))
        con.execute("DELETE FROM teams WHERE round_no=1 AND pool=?", (code,))
        clear_tie_resolution(con, 1)
        con.execute("DELETE FROM pools WHERE code=?", (code,))
        con.execute("UPDATE view_state SET mode='board',team_id=NULL,pool_filter=NULL WHERE id=1")
    return jsonify(make_snapshot())


@app.post("/api/qualify-count")
def set_qualify_count():
    data = request.json or {}
    count = int(data.get("count", 0))
    if not 1 <= count <= 20:
        return jsonify(error="Choose between 1 and 20 advancing teams per pool."), 400
    with connect() as con:
        current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
        if current_round != 1:
            return jsonify(error="The advancing count can only be changed during Round 1."), 409
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Finish the active tie-break before changing the advancing count."), 409
        con.execute("UPDATE event_state SET qualify_per_pool=? WHERE id=1", (count,))
        clear_tie_resolution(con, 1)
    return jsonify(make_snapshot())


@app.post("/api/view")
def set_view():
    data = request.json or {}
    mode = str(data.get("mode", ""))
    if mode == "opening":
        with connect() as con:
            con.execute("UPDATE view_state SET mode='opening',team_id=NULL,pool_filter=NULL,results_round=NULL WHERE id=1")
        return jsonify(make_snapshot())
    if mode == "board":
        pool = data.get("pool") or None
        with connect() as con:
            current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
            if pool and (current_round != 1 or not con.execute("SELECT 1 FROM pools WHERE code=?", (pool,)).fetchone()):
                return jsonify(error="Pool-only display is available for Round 1 pools."), 400
            con.execute("UPDATE view_state SET mode='board',team_id=NULL,pool_filter=?,results_round=NULL WHERE id=1", (pool,))
        return jsonify(make_snapshot())
    if mode == "tie":
        with connect() as con:
            if not con.execute("SELECT round_no FROM tie_state WHERE id=1").fetchone()["round_no"]:
                return jsonify(error="There is no tie-break slide to show."), 404
            con.execute("UPDATE view_state SET mode='tie',team_id=NULL,pool_filter=NULL,results_round=NULL WHERE id=1")
        return jsonify(make_snapshot())
    if mode == "results":
        try:
            results_round = int(data.get("round", 0))
        except (TypeError, ValueError):
            return jsonify(error="Choose a valid results round."), 400
        with connect() as con:
            current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
            if results_round not in (1, 2, 3) or results_round > current_round:
                return jsonify(error="Results for that round are not available yet."), 409
            con.execute("UPDATE view_state SET mode='results',team_id=NULL,pool_filter=NULL,results_round=? WHERE id=1", (results_round,))
        return jsonify(make_snapshot())
    if mode == "celebrate":
        with connect() as con:
            current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
            finalists = con.execute("SELECT id,score FROM teams WHERE round_no=3 AND active=1 ORDER BY score DESC,seed_order").fetchall()
            tie_winner = con.execute("SELECT team_id FROM tie_winners WHERE round_no=3 LIMIT 1").fetchone()
            has_winner = bool(tie_winner) or (len(finalists) >= 2 and finalists[0]["score"] > finalists[1]["score"])
            if current_round != 3 or not has_winner:
                return jsonify(error="A clear final winner is needed before showing the celebration."), 409
            con.execute("UPDATE view_state SET mode='celebrate',team_id=NULL,pool_filter=NULL,results_round=NULL WHERE id=1")
        return jsonify(make_snapshot())
    if mode == "podium":
        if not make_snapshot()["podium"]:
            return jsonify(error="A final winner is needed before showing the podium."), 409
        with connect() as con:
            con.execute("UPDATE view_state SET mode='podium',team_id=NULL,pool_filter=NULL,results_round=NULL WHERE id=1")
        return jsonify(make_snapshot())
    if mode != "team":
        return jsonify(error="Choose the board or a team slide."), 400
    team_id = int(data.get("team_id", 0))
    with connect() as con:
        current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
        team = con.execute("SELECT id,pool FROM teams WHERE id=? AND round_no=? AND active=1", (team_id, current_round)).fetchone()
        if not team:
            return jsonify(error="Choose a team in the active round."), 404
        con.execute("UPDATE view_state SET mode='team',team_id=? WHERE id=1", (team_id,))
    return jsonify(make_snapshot())


@app.post("/api/tie/start")
def start_tie():
    data = request.json or {}
    pool = str(data.get("pool", "")).strip().upper()
    with connect() as con:
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Resolve the current tie-break first."), 409
        round_no = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
        if round_no == 3 and pool == "THIRD":
            candidates = third_place_candidates(con)
            if len(candidates) < 2:
                return jsonify(error="There is no tie for third place."), 400
            cutoff = candidates[0]["score"]
            if con.execute("SELECT 1 FROM tie_resolutions WHERE round_no=2 AND pool='THIRD' AND cutoff_score=?", (cutoff,)).fetchone():
                return jsonify(error="The third-place tie-break has already been resolved."), 400
            begin_tie(con, 2, "THIRD", cutoff, 1, candidates)
            con.commit()
            return jsonify(make_snapshot())
        if round_no == 1 and pool not in [r["code"] for r in con.execute("SELECT code FROM pools")]:
            return jsonify(error="Choose a valid pool."), 400
        expected_pool = pool if round_no == 1 else "SF" if round_no == 2 else "FINAL" if round_no == 3 else None
        if pool != expected_pool:
            return jsonify(error="Choose a pool in the current round."), 400
        error = start_tie_at_cutoff(con, round_no, pool)
        if error:
            return jsonify(error=error), 400
    return jsonify(make_snapshot())


@app.post("/api/answer-mark")
def set_answer_mark():
    data = request.json or {}
    team_id = int(data.get("team_id", 0))
    position = int(data.get("position", 0))
    result = data.get("result")
    if position not in range(1, 6) or result not in ("correct", "incorrect", None):
        return jsonify(error="Choose one of the five answers and a valid result."), 400
    with connect() as con:
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Finish the active tie-break before changing round scores."), 409
        current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
        team = con.execute("SELECT id,pool FROM teams WHERE id=? AND round_no=? AND active=1", (team_id, current_round)).fetchone()
        if not team:
            return jsonify(error="Choose a team in the active round."), 404
        previous = con.execute(
            "SELECT result FROM answer_marks WHERE team_id=? AND position=?", (team_id, position)
        ).fetchone()
        old_point = 10 if previous and previous["result"] == "correct" else 0
        new_point = 10 if result == "correct" else 0
        con.execute("INSERT INTO answer_marks(team_id,position,result) VALUES(?,?,?) ON CONFLICT(team_id,position) DO UPDATE SET result=excluded.result", (team_id, position, result))
        delta = new_point - old_point
        if delta:
            con.execute("UPDATE teams SET score=MAX(0,score+?) WHERE id=?", (delta, team_id))
            clear_tie_resolution(con, current_round, team["pool"])
    return jsonify(make_snapshot())


@app.post("/api/timer/start")
def start_question_timer():
    data = request.json or {}
    team_id = int(data.get("team_id", 0))
    position = int(data.get("position", 0))
    try:
        duration = float(data.get("duration", 10))
    except (TypeError, ValueError):
        return jsonify(error="Enter a valid timer duration."), 400
    if position not in range(1, 6) or not 1 <= duration <= 600:
        return jsonify(error="Use question 1–5 and a timer from 1 to 600 seconds."), 400
    with connect() as con:
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Question timers are paused during a tie-break."), 409
        round_no = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
        team = con.execute("SELECT id FROM teams WHERE id=? AND active=1 AND round_no=?", (team_id, round_no)).fetchone()
        if not team:
            return jsonify(error="Focus an active team before starting its question timer."), 404
        now = time.time()
        con.execute("""UPDATE question_timers SET status=CASE WHEN ends_at>? THEN 'stopped' ELSE 'expired' END,
            remaining=MAX(0,ends_at-?),updated_at=? WHERE status='running' AND (team_id!=? OR position!=?)""",
            (now, now, now, team_id, position))
        con.execute("""INSERT INTO question_timers(team_id,position,status,duration,started_at,ends_at,remaining,updated_at)
            VALUES(?,?,'running',?,?,?,?,?) ON CONFLICT(team_id,position) DO UPDATE SET
            status='running',duration=excluded.duration,started_at=excluded.started_at,
            ends_at=excluded.ends_at,remaining=excluded.remaining,updated_at=excluded.updated_at""",
            (team_id, position, duration, now, now + duration, duration, now))
        con.execute("UPDATE view_state SET mode='team',team_id=?,pool_filter=NULL WHERE id=1", (team_id,))
    return jsonify(make_snapshot())


@app.post("/api/timer/stop")
def stop_question_timer():
    data = request.json or {}
    team_id = int(data.get("team_id", 0))
    position = int(data.get("position", 0))
    if position not in range(1, 6):
        return jsonify(error="Choose one of the five question timers."), 400
    with connect() as con:
        timer = con.execute("SELECT * FROM question_timers WHERE team_id=? AND position=?", (team_id, position)).fetchone()
        if not timer:
            return jsonify(error="This question timer has not been started."), 404
        now = time.time()
        remaining = max(0, timer["ends_at"] - now) if timer["status"] == "running" else timer["remaining"]
        status = "stopped" if timer["status"] == "running" and remaining > 0 else "expired" if timer["status"] == "running" else timer["status"]
        con.execute("UPDATE question_timers SET status=?,remaining=?,updated_at=? WHERE team_id=? AND position=?", (status, remaining, now, team_id, position))
    return jsonify(make_snapshot())


@app.post("/api/tie/mark")
def mark_tie_answer():
    data = request.json or {}
    team_id = int(data.get("team_id", 0))
    result = data.get("result")
    if result not in ("correct", "incorrect"):
        return jsonify(error="Choose correct or incorrect."), 400
    with connect() as con:
        tie = con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()
        if not tie["active"]:
            return jsonify(error="There is no active tie-break."), 409
        updated = con.execute("UPDATE tie_entries SET result=? WHERE team_id=? AND status='active'", (result, team_id))
        if updated.rowcount != 1:
            return jsonify(error="That team is not active in this tie-break."), 404
    return jsonify(make_snapshot())


@app.post("/api/tie/resolve")
def resolve_tie_question():
    with connect() as con:
        tie = con.execute("SELECT * FROM tie_state WHERE id=1").fetchone()
        if not tie["active"]:
            return jsonify(error="There is no active tie-break."), 409
        active = con.execute("SELECT team_id,result FROM tie_entries WHERE status='active'").fetchall()
        if not active or any(row["result"] is None for row in active):
            return jsonify(error="Mark every active team's answer before resolving this question."), 400
        correct = [row["team_id"] for row in active if row["result"] == "correct"]
        needed = tie["needed"]
        finish = False
        if not correct:
            con.execute("UPDATE tie_entries SET result=NULL WHERE status='active'")
        elif len(correct) == 1:
            con.execute("UPDATE tie_entries SET status='qualified' WHERE team_id=?", (correct[0],))
            needed -= 1
            con.execute("UPDATE tie_state SET needed=? WHERE id=1", (needed,))
            if needed == 0:
                con.execute("UPDATE tie_entries SET status='eliminated' WHERE status='active'")
                finish = True
            else:
                con.execute("UPDATE tie_entries SET result=NULL WHERE status='active'")
        else:
            if len(correct) < needed:
                con.executemany("UPDATE tie_entries SET status='qualified' WHERE team_id=?", [(team_id,) for team_id in correct])
                needed -= len(correct)
                con.execute("UPDATE tie_state SET needed=? WHERE id=1", (needed,))
                con.execute("UPDATE tie_entries SET result=NULL WHERE status='active'")
            else:
                con.execute("UPDATE tie_entries SET status='eliminated' WHERE status='active' AND result='incorrect'")
                remaining = con.execute("SELECT COUNT(*) FROM tie_entries WHERE status='active'").fetchone()[0]
                if remaining == needed:
                    con.execute("UPDATE tie_entries SET status='qualified' WHERE status='active'")
                    finish = True
                else:
                    con.execute("UPDATE tie_entries SET result=NULL WHERE status='active'")
        if finish:
            winners = [row["team_id"] for row in con.execute("SELECT team_id FROM tie_entries WHERE status='qualified'")]
            con.execute("INSERT OR REPLACE INTO tie_resolutions(round_no,pool,cutoff_score,needed) VALUES(?,?,?,?)", (tie["round_no"], tie["pool"], tie["cutoff_score"], len(winners)))
            con.execute("DELETE FROM tie_winners WHERE round_no=? AND pool=? AND cutoff_score=?", (tie["round_no"], tie["pool"], tie["cutoff_score"]))
            con.executemany("INSERT INTO tie_winners(round_no,pool,cutoff_score,team_id) VALUES(?,?,?,?)", [(tie["round_no"], tie["pool"], tie["cutoff_score"], team_id) for team_id in winners])
            con.execute("UPDATE tie_state SET active=0 WHERE id=1")
        else:
            con.execute("UPDATE tie_state SET question_no=question_no+1 WHERE id=1")
    return jsonify(make_snapshot())


@app.post("/api/team/remove")
def remove_team():
    data = request.json or {}
    team_id = int(data.get("team_id", 0))
    with connect() as con:
        current_round = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()["round_no"]
        team = con.execute(
            "SELECT round_no,active FROM teams WHERE id=?", (team_id,)
        ).fetchone()
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Finish the active tie-break before removing teams."), 409
        if not team or team["round_no"] != current_round or not team["active"]:
            return jsonify(error="Only a team in the active round can be removed."), 409
        has_legacy_questions = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='questions'"
        ).fetchone()
        if has_legacy_questions:
            con.execute("DELETE FROM questions WHERE team_id=?", (team_id,))
        clear_tie_resolution(con, current_round, con.execute("SELECT pool FROM teams WHERE id=?", (team_id,)).fetchone()["pool"])
        con.execute("DELETE FROM teams WHERE id=?", (team_id,))
        con.execute("UPDATE view_state SET mode='board',team_id=NULL,pool_filter=NULL WHERE id=1 AND team_id=?", (team_id,))
    return jsonify(make_snapshot())


@app.post("/api/advance")
def advance_round():
    with connect() as con:
        if con.execute("SELECT active FROM tie_state WHERE id=1").fetchone()["active"]:
            return jsonify(error="Resolve the active tie-break before advancing."), 409
        state = con.execute("SELECT round_no FROM event_state WHERE id=1").fetchone()
        round_no = state["round_no"]
        if round_no >= 3:
            return jsonify(error="The final is already in progress."), 400
        if round_no == 1:
            qualified = []
            pools = [row["code"] for row in con.execute("SELECT code FROM pools ORDER BY code")]
            advance_count = con.execute("SELECT qualify_per_pool FROM event_state WHERE id=1").fetchone()[0]
            for pool in pools:
                pool_teams = con.execute("SELECT * FROM teams WHERE active=1 AND round_no=1 AND pool=? ORDER BY score DESC,seed_order", (pool,)).fetchall()
                status, selected = choose_qualifiers(con, 1, pool, pool_teams, advance_count)
                if status == "error":
                    return jsonify(error=f"Pool {pool} needs at least {advance_count} active teams to advance."), 400
                if status == "tie":
                    con.commit()
                    return jsonify(make_snapshot())
                qualified.extend(selected)
            con.execute("UPDATE teams SET active=0 WHERE round_no=1")
            for index, row in enumerate(qualified, 1):
                cur = con.execute("INSERT INTO teams(name,pool,round_no,active,score,seed_order,source_team_id) VALUES(?, 'SF', 2, 1, 0, ?, ?)", (row["name"], index, row["id"]))
                con.executemany("INSERT INTO answer_marks(team_id,position,result) VALUES(?,?,NULL)", [(cur.lastrowid, pos) for pos in range(1, 6)])
            con.execute("UPDATE event_state SET round_no=2,pool='SF' WHERE id=1")
        else:
            semi_teams = con.execute("SELECT * FROM teams WHERE active=1 AND round_no=2 ORDER BY score DESC,seed_order").fetchall()
            status, qualified = choose_qualifiers(con, 2, "SF", semi_teams, 2)
            if status == "error":
                return jsonify(error="There are not enough semifinalists to seed the final."), 400
            if status == "tie":
                con.commit()
                return jsonify(make_snapshot())
            con.execute("UPDATE teams SET active=0 WHERE round_no=2")
            for index, row in enumerate(qualified, 1):
                cur = con.execute("INSERT INTO teams(name,pool,round_no,active,score,seed_order,source_team_id) VALUES(?, 'FINAL', 3, 1, 0, ?, ?)", (row["name"], index, row["id"]))
                con.executemany("INSERT INTO answer_marks(team_id,position,result) VALUES(?,?,NULL)", [(cur.lastrowid, pos) for pos in range(1, 6)])
            con.execute("UPDATE event_state SET round_no=3,pool='FINAL' WHERE id=1")
            con.execute("UPDATE view_state SET mode='board',team_id=NULL,pool_filter=NULL WHERE id=1")
        con.execute("UPDATE view_state SET mode='board',team_id=NULL,pool_filter=NULL WHERE id=1")
    return jsonify(make_snapshot())


@app.post("/api/reset")
def reset():
    with connect() as con:
        # Semifinal and final rows are generated copies of Round 1 qualifiers.
        # Keep the Round 1 roster and only discard those derived entries.
        has_legacy_questions = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='questions'"
        ).fetchone()
        if has_legacy_questions:
            con.execute("DELETE FROM questions WHERE team_id IN (SELECT id FROM teams WHERE round_no>1)")
        con.execute("DELETE FROM teams WHERE round_no>1")
        con.execute("UPDATE teams SET round_no=1,active=1,score=0 WHERE round_no=1")
        con.execute("UPDATE event_state SET round_no=1,pool='A' WHERE id=1")
        con.execute("UPDATE answer_marks SET result=NULL WHERE team_id IN (SELECT id FROM teams)")
        con.execute("DELETE FROM question_timers")
        con.execute("UPDATE view_state SET mode='board',team_id=NULL,pool_filter=NULL WHERE id=1")
        con.execute("UPDATE tie_state SET active=0,round_no=NULL,pool=NULL,cutoff_score=NULL,needed=NULL,question_no=1 WHERE id=1")
        con.execute("DELETE FROM tie_entries")
        con.execute("DELETE FROM tie_winners")
        con.execute("DELETE FROM tie_resolutions")
    return jsonify(make_snapshot())


init_db()

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
