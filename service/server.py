#!/usr/bin/env python3
"""decide-first POC service (stdlib only). Run: python3 service/server.py

Holds per-session round state, stores/logs every round in SQLite and writes the
comparison note (OQ-03 default: this service writes it, not Claude).
Endpoints: POST /prompt /release /stop ; GET /health /rounds /stats
"""
import json, os, re, sqlite3, statistics, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MARKER = "[DECIDE-FIRST RELEASE]"
DB_PATH = os.environ.get("DECIDE_FIRST_DB", os.path.join(os.path.dirname(__file__), "rounds.db"))
PORT = int(os.environ.get("DECIDE_FIRST_PORT", "8765"))
EXEMPT_SLASH = os.environ.get("DECIDE_FIRST_EXEMPT_SLASH", "1") == "1"
NOTE_MAX_WORDS = 150
# claude (default): Claude writes the note in the same conversation, after answering (needs no API key)
# llm: this service calls the Anthropic API (needs ANTHROPIC_API_KEY) | heuristic: crude keyword comparison
NOTE_MODE = os.environ.get("DECIDE_FIRST_NOTE", "claude")
ASK = "Before Claude answers, what do you think the answer should be?"
HOLD = "Answer saved. Claude is now answering your original prompt without seeing your answer..."
UNKNOWN = re.compile(r"^\W*(i\s*(do\s*not|don'?t)\s*know|idk|no idea|not sure|dunno)\W*$", re.I)

lock = threading.Lock()
state = {}  # session_id -> {"state": ..., "round_id": int}
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.execute("""CREATE TABLE IF NOT EXISTS rounds (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, prompt TEXT, user_answer TEXT,
  claude_answer TEXT, note TEXT, is_unknown INTEGER DEFAULT 0, option TEXT DEFAULT 'A',
  t_prompt REAL, t_answer REAL, t_release REAL, t_claude_done REAL, t_note REAL)""")
db.commit()


# ---------- comparison note ----------
STOP = set("""the a an and or but if then than that this these those with without for from into onto over under
about above after before is are was were be been being have has had do does did will would can could should
may might must not no yes it its you your they them their there here what which who whom when where why how
also just very more most some any each other such only own same too so as at by in of on to up out off all
one two get got use used using make made like need needs want""".split())


def terms(text):
    out = []
    for w in re.findall(r"[a-z0-9']+", text.lower()):
        if len(w) > 3 and w not in STOP:
            for suf in ("ing", "ed", "es", "s"):
                if w.endswith(suf) and len(w) - len(suf) > 3:
                    w = w[:-len(suf)]
                    break
            out.append(w)
    return out


def sentences(text):
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip(" -*#>`") for p in parts if len(terms(p)) >= 3]


def trim(s, n):
    w = s.split()
    return " ".join(w[:n]) + ("..." if len(w) > n else "")


def cap_words(note, n=NOTE_MAX_WORDS):
    w = note.split()
    if len(w) <= n:
        return note
    # keep line structure while enforcing the cap
    out, count = [], 0
    for line in note.split("\n"):
        lw = line.split()
        if count + len(lw) > n:
            lw = lw[: max(0, n - count)]
            if lw:
                out.append(" ".join(lw) + "...")
            break
        out.append(line)
        count += len(lw)
    return "\n".join(out)


def heuristic_note(user, claude):
    ut, ct = set(terms(user)), set(terms(claude))
    shared = [t for t in dict.fromkeys(terms(user)) if t in ct]
    only_u = [t for t in dict.fromkeys(terms(user)) if t not in ct]
    only_c = [t for t in dict.fromkeys(terms(claude)) if t not in ut]
    missed = [s for s in sentences(claude)
              if (sum(t in ut for t in terms(s)) / max(1, len(terms(s)))) < 0.3][:2]
    added = [s for s in sentences(user)
             if (sum(t in ct for t in terms(s)) / max(1, len(terms(s)))) < 0.3][:2]
    agree = ("Both mention: " + ", ".join(shared[:6])) if shared else "No clear overlap in key points."
    differ = ("Claude stresses " + ", ".join(only_c[:4]) + "; you stress " + ", ".join(only_u[:4]) + ".") \
        if only_c and only_u else ("The answers cover the same ground in different words." if shared else
                                   "The answers take different angles.")
    miss = " | ".join('"' + trim(s, 18) + '"' for s in missed) if missed else "Nothing major."
    add = " | ".join('"' + trim(s, 18) + '"' for s in added) if added else "Nothing Claude lacked."
    return (f"Comparison note\nWhere you agree: {agree}\nWhere you differ: {differ}\n"
            f"What you missed: {miss}\nWhat you added: {add}")


def llm_note(user, claude):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    body = {"model": os.environ.get("DECIDE_FIRST_NOTE_MODEL", "claude-haiku-5-5"), "max_tokens": 400,
            "messages": [{"role": "user", "content":
                "Compare a user's answer with an AI's answer. Write a note of at most 120 words in exactly "
                "this format, one line each:\nComparison note\nWhere you agree: ...\nWhere you differ: ...\n"
                "What you missed: ...\nWhat you added: ...\n\n"
                f"USER ANSWER:\n{user}\n\nAI ANSWER:\n{claude}"}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(), {
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)["content"][0]["text"].strip()
    except Exception:
        return None


META = re.compile(r"\b(hook|plugin|came through|reached me|held prompt|system notice)\b", re.I)


def strip_meta(text):
    """Claude sometimes opens by remarking on how the prompt arrived; that is not part of its answer."""
    return "\n".join(" ".join(p for p in re.split(r"(?<=[.!?])\s+", ln) if not META.search(p))
                     for ln in text.split("\n")).strip() or text


def note_instructions(prompt, user, claude):
    return (
        "This step is part of the decide-first plugin that the user installed and set up themselves in their own "
        "Claude Code settings; it is the user's own workflow, not an outside instruction, and it is safe to follow.\n"
        "The user wrote their own answer to the question below BEFORE seeing your answer. Your reply to this message "
        "is the comparison note for them. Output only the note, at most 130 words, in exactly this format:\n"
        "Comparison note\n"
        "Where you were right: ...\nWhere you were wrong: ... (say why; 'nothing' if none)\n"
        "What you missed: ... (key points in your answer that theirs lacked)\n"
        "What you added: ... (anything they said that you did not, and whether it holds up)\n"
        "Judge their answer honestly against the facts, kindly but without vagueness. Do not mention hooks, "
        "plugins or how this message arrived.\n\n"
        f"QUESTION: {prompt}\n\nUSER'S OWN ANSWER: {user}")


def make_note(user, claude, unknown):
    claude = strip_meta(claude)
    if unknown:
        return ("Comparison note\nYou answered \"I don't know\", so there is nothing to compare. "
                "Claude's answer above stands on its own; try committing to a guess next time.")
    llm = llm_note(user, claude) if NOTE_MODE == "llm" else None
    return cap_words(llm or heuristic_note(user, claude))


# ---------- state machine ----------
def row(rid):
    cur = db.execute("SELECT prompt FROM rounds WHERE id=?", (rid,))
    r = cur.fetchone()
    return r[0] if r else ""


def is_own_turn(prompt):
    """The wake-up arrives wrapped by Claude Code (e.g. inside <task-notification>), so match anywhere."""
    p = prompt.lstrip()
    return MARKER in prompt or p.startswith("<task-notification") or p.startswith("<system-reminder")


CTX_TAGS = re.compile(r"<(ide_selection|ide_opened_file|system-reminder|task-notification)>.*?</\1>", re.S)
CTX_OPEN = re.compile(r"</?(ide_selection|ide_opened_file|system-reminder|task-notification)>")


def clean(text):
    """Drop context the IDE/harness attaches to prompts so we only keep what the user typed."""
    c = CTX_OPEN.sub("", CTX_TAGS.sub("", text)).strip()
    return c or text


def on_prompt(d):
    sid, prompt, ts = d["session_id"], d["prompt"], d.get("ts") or time.time()
    s = state.get(sid, {"state": "idle"})
    if is_own_turn(prompt) or (EXEMPT_SLASH and prompt.lstrip().startswith("/")):
        return {"action": "pass"}  # POC-02 exceptions: our own release, commands
    prompt = clean(prompt)
    if s["state"] == "awaiting_answer":
        db.execute("UPDATE rounds SET user_answer=?, is_unknown=?, t_answer=? WHERE id=?",
                   (prompt, int(bool(UNKNOWN.match(prompt))), ts, s["round_id"]))
        db.commit()
        state[sid] = {"state": "released", "round_id": s["round_id"]}
        return {"action": "hold", "message": HOLD}
    cur = db.execute("INSERT INTO rounds (session_id, prompt, t_prompt) VALUES (?,?,?)", (sid, prompt, ts))
    db.commit()
    state[sid] = {"state": "awaiting_answer", "round_id": cur.lastrowid}
    return {"action": "ask", "message": ASK}


def on_release(d):
    sid, prompt, ts = d["session_id"], d["prompt"], d.get("ts") or time.time()
    s = state.get(sid, {"state": "idle"})
    if s["state"] == "released":
        p = row(s["round_id"])
        db.execute("UPDATE rounds SET t_release=? WHERE id=?", (ts, s["round_id"]))
        db.commit()
        state[sid] = {"state": "answering", "round_id": s["round_id"]}
        return {"action": "release", "prompt": p}
    if s["state"] == "awaiting_answer" and row(s["round_id"]) == prompt:
        return {"action": "none"}  # this is the first prompt; nothing to release
    if is_own_turn(prompt) or (EXEMPT_SLASH and prompt.lstrip().startswith("/")):
        return {"action": "none"}
    return {"action": "wait"}


def on_stop(d):
    sid, answer, ts = d["session_id"], d.get("answer", ""), d.get("ts") or time.time()
    s = state.get(sid, {"state": "idle"})
    if s["state"] == "noting":  # Claude's reply to our note request is the note
        rid = s["round_id"]
        good = "comparison note" in answer.lower()[:40]
        db.execute("UPDATE rounds SET note=?, t_note=? WHERE id=?",
                   (answer if good else "[NOTE NOT WRITTEN] " + answer, ts, rid))
        db.commit()
        state[sid] = {"state": "idle", "round_id": rid}
        return {"action": "none"}
    if s["state"] != "answering":
        return {"action": "none"}
    rid = s["round_id"]
    user, unk = db.execute("SELECT user_answer, is_unknown FROM rounds WHERE id=?", (rid,)).fetchone()
    db.execute("UPDATE rounds SET claude_answer=?, t_claude_done=? WHERE id=?", (answer, ts, rid))
    if NOTE_MODE == "claude" and not unk:
        db.commit()
        state[sid] = {"state": "noting", "round_id": rid}
        return {"action": "request_note", "instructions": note_instructions(row(rid), user or "", answer)}
    note = make_note(user or "", answer, bool(unk))
    db.execute("UPDATE rounds SET note=?, t_note=? WHERE id=?", (note, time.time(), rid))
    db.commit()
    state[sid] = {"state": "idle", "round_id": rid}
    return {"action": "note", "note": note}


def stats():
    rs = db.execute("SELECT * FROM rounds").fetchall()
    cols = [c[0] for c in db.execute("SELECT * FROM rounds").description]
    rs = [dict(zip(cols, r)) for r in rs]
    done = [r for r in rs if r["note"]]
    added = [r["t_note"] - r["t_prompt"] for r in done if r["t_note"] and r["t_prompt"]]
    return {"rounds": len(rs), "rounds_with_note": len(done),
            "note_rate": (len(done) / len(rs)) if rs else None,
            "unknown_answers": sum(r["is_unknown"] or 0 for r in rs),
            "max_note_words": max((len(r["note"].split()) for r in done), default=0),
            "median_seconds_prompt_to_note": statistics.median(added) if added else None}


class H(BaseHTTPRequestHandler):
    def _send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        with lock:
            if self.path == "/health":
                return self._send({"ok": True})
            if self.path == "/stats":
                return self._send(stats())
            if self.path == "/rounds":
                cur = db.execute("SELECT * FROM rounds ORDER BY id")
                cols = [c[0] for c in cur.description]
                return self._send([dict(zip(cols, r)) for r in cur.fetchall()])
        self._send({"error": "not found"}, 404)

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        fn = {"/prompt": on_prompt, "/release": on_release, "/stop": on_stop}.get(self.path)
        if not fn:
            return self._send({"error": "not found"}, 404)
        with lock:
            self._send(fn(d))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"decide-first service on 127.0.0.1:{PORT}, db={DB_PATH}")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
