"""Local diagnostics. Store timings and counts, never prompts, tool arguments or answers."""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager, closing
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

DB = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "HR_System" / "agent.sqlite3"
CURRENT = ContextVar("agent_trace", default=None)
FEEDBACK = {"helpful", "wrong", "missing", "irrelevant", "brief", ""}


@contextmanager
def database():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB, timeout=2)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS traces (
            id TEXT PRIMARY KEY, task TEXT NOT NULL, details TEXT NOT NULL,
            feedback TEXT NOT NULL DEFAULT '')""")
        db.execute("""CREATE TABLE IF NOT EXISTS costs (
            id TEXT, step INTEGER, usd REAL, PRIMARY KEY(id,step))""")
        db.execute("""CREATE TABLE IF NOT EXISTS evaluations (
            id INTEGER PRIMARY KEY, details TEXT NOT NULL)""")
        yield db


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def elapsed(start):
    return round((time.perf_counter() - start) * 1000)


@contextmanager
def trace(scene, parent=None, *, evaluation=False, persist=True):
    uid = uuid.uuid4().hex
    run = dict(id=uid, task=uid, scene=scene, time=now(), status="ok", steps=[], evaluation=evaluation)
    token = CURRENT.set(run)
    started = time.perf_counter()
    try:
        yield run
    except Exception:
        if run["status"] == "ok":
            run["status"] = "failed"
        raise
    finally:
        CURRENT.reset(token)
        run["ms"] = elapsed(started)
        if persist:
            try:
                with database() as db:
                    if scene == "recording" and parent:
                        row = db.execute("SELECT details FROM traces WHERE id=? AND task=id", (parent,)).fetchone()
                        if row and json.loads(row[0])["scene"] == scene:
                            run["task"] = parent
                    db.execute("INSERT INTO traces(id,task,details) VALUES(?,?,?)",
                               (uid, run["task"], json.dumps(run, ensure_ascii=False)))
                    db.execute("""DELETE FROM costs WHERE id IN (SELECT id FROM traces WHERE task IN
                               (SELECT id FROM traces WHERE task=id ORDER BY rowid DESC LIMIT -1 OFFSET 500))""")
                    db.execute("""DELETE FROM traces WHERE task IN
                               (SELECT id FROM traces WHERE task=id ORDER BY rowid DESC LIMIT -1 OFFSET 500)""")
            except (OSError, sqlite3.Error):
                run["id"] = None  # A diagnostic outage must not lose a valid draft.


def event(kind, **metrics):
    run = CURRENT.get()
    if run is not None:
        run["steps"].append(dict(kind=kind, **metrics))


def call_model(complete, messages, phase="generate"):
    run = CURRENT.get()
    if run is None:
        return complete(messages)
    started = time.perf_counter()
    event("model", phase=phase)
    step = run["steps"][-1]
    try:
        return complete(messages)
    except Exception:
        step["failed"] = True
        raise
    finally:
        step["ms"] = elapsed(started)


def usage(stats):
    run = CURRENT.get()
    if not run or not run["steps"] or run["steps"][-1]["kind"] != "model":
        return None
    for name, key in (("input", "prompt_tokens"), ("output", "completion_tokens")):
        value = stats.get(key)
        if type(value) is int and value >= 0:
            run["steps"][-1][name] = value
    return run["id"], len(run["steps"]) - 1


def charge(ref, usd):
    if ref and usd is not None:
        try:
            with database() as db:
                db.execute("INSERT OR REPLACE INTO costs VALUES(?,?,?)", (*ref, usd))
        except (OSError, sqlite3.Error):
            pass


def record_feedback(task, rating):
    if not isinstance(task, str) or not isinstance(rating, str) or rating not in FEEDBACK:
        raise ValueError
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT details,feedback FROM traces WHERE id=? AND task=id", (task,)).fetchone()
        if not row or json.loads(row[0])["evaluation"]:
            raise ValueError
        db.execute("UPDATE traces SET feedback=? WHERE id=?", (rating, task))
        return json.loads(row[0])["scene"], row[1] != rating


def save_eval(report):
    with database() as db:
        db.execute("INSERT INTO evaluations(details) VALUES(?)", (json.dumps(report, ensure_ascii=False),))
        db.execute("DELETE FROM evaluations WHERE id NOT IN (SELECT id FROM evaluations ORDER BY id DESC LIMIT 50)")


def dashboard():
    with database() as db:
        costs = {(uid, step): price for uid, step, price in db.execute("SELECT * FROM costs")}
        tasks = {}
        for task, details, rating in db.execute("SELECT task,details,feedback FROM traces ORDER BY rowid"):
            run = json.loads(details)
            for i, step in enumerate(run["steps"]):
                if (run["id"], i) in costs:
                    step["usd"] = costs[run["id"], i]
            item = tasks.setdefault(task, dict(id=task, scene=run["scene"], feedback=rating, time=run["time"],
                                               model=run.get("model"), evaluation=run["evaluation"], runs=[]))
            item["runs"].append(run)
        reports = [json.loads(row[0]) for row in db.execute("SELECT details FROM evaluations ORDER BY id DESC LIMIT 10")]
    return dict(tasks=list(reversed(tasks.values())), reports=reports)
