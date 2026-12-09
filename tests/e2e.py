#!/usr/bin/env python3
"""Drives hooks.py against a live service, simulating Claude Code's hook calls."""
import json, os, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "hooks", "hooks.py")
PORT = "8799"
env = dict(os.environ, DECIDE_FIRST_URL=f"http://127.0.0.1:{PORT}", DECIDE_FIRST_NOTE="heuristic")


def hook(cmd, payload, e=env):
    p = subprocess.run([sys.executable, HOOK, cmd], input=json.dumps(payload), capture_output=True,
                       text=True, env=e, timeout=30)
    return p.returncode, p.stdout, p.stderr


ok = True
def check(name, cond):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name)


db = tempfile.mktemp(suffix=".db")
srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "service", "server.py")],
                       env=dict(env, DECIDE_FIRST_PORT=PORT, DECIDE_FIRST_DB=db), stdout=subprocess.DEVNULL)
time.sleep(1)
try:
    S = {"session_id": "s1"}
    # POC-01/02: first prompt gets blocked with the question
    rc, out, _ = hook("prompt", {**S, "prompt": "Why is the sky blue?"})
    check("POC-01 question shown, prompt blocked", json.loads(out)["decision"] == "block" and "what do you think" in out)
    rc, _, _ = hook("release", {**S, "prompt": "Why is the sky blue?"})
    check("first prompt: no release", rc == 0)
    # reply is stored + blocked, never re-triggers question; async hook releases original prompt only
    import threading
    res = {}
    t = threading.Thread(target=lambda: res.update(r=hook("release", {**S, "prompt": "Rayleigh scattering of sunlight, blue scatters more"})))
    t.start(); time.sleep(0.3)
    rc, out, _ = hook("prompt", {**S, "prompt": "Rayleigh scattering of sunlight, blue scatters more"})
    check("POC-02 reply blocked as hold, not re-asked", "saved" in json.loads(out)["reason"])
    t.join()
    rc, _, err = res["r"]
    check("POC-03/04 release exit 2 carries original prompt only",
          rc == 2 and "Why is the sky blue?" in err and "Rayleigh" not in err)
    # stop: note
    answer = "The sky is blue because of Rayleigh scattering: shorter wavelengths scatter more. Violet is absorbed high up. Human eyes are less sensitive to violet."
    rc, out, _ = hook("stop", {**S, "last_assistant_message": answer})
    reason = json.loads(out)["reason"]
    check("POC-06 note delivered after answer", "Comparison note" in reason)
    note = reason.split("\n\n", 1)[1]
    check("POC-07 four parts", all(k in note for k in ("agree", "differ", "missed", "added")))
    check("POC-07 <=150 words", len(note.split()) <= 150)
    rc, out, _ = hook("stop", {**S, "stop_hook_active": True, "last_assistant_message": "note shown"})
    check("no loop after note", out.strip() == "")
    # own marker + slash exempt
    rc, out, _ = hook("prompt", {**S, "prompt": "[DECIDE-FIRST RELEASE] x"})
    check("POC-02 own turns pass", out.strip() == "")
    rc, out, _ = hook("prompt", {**S, "prompt": "<task-notification><summary>Stop hook feedback</summary>[DECIDE-FIRST RELEASE] Why?</task-notification>"})
    check("wrapped wake-up passes through (no new question)", out.strip() == "")
    hook("prompt", {"session_id": "s3", "prompt": "Why?\n<ide_selection>junk from file</ide_selection>"})
    hook("prompt", {"session_id": "s3", "prompt": "my guess\n<ide_selection>junk from file</ide_selection>"})
    import urllib.request as _u
    rr = json.load(_u.urlopen(f"http://127.0.0.1:{PORT}/rounds"))
    s3 = [r for r in rr if r["session_id"] == "s3"][0]
    check("IDE context stripped from prompt/answer", "junk" not in s3["prompt"] + s3["user_answer"] and s3["user_answer"] == "my guess")
    sys.path.insert(0, os.path.join(ROOT, "service"))
    os.environ["DECIDE_FIRST_DB"] = tempfile.mktemp(suffix=".db")
    import server as _srv
    st = _srv.strip_meta("A hook message came through carrying the question, so here is an answer. Gravity bends light.")
    check("meta remark about the hook stripped from note input", "hook" not in st and "Gravity" in st)
    # I don't know
    hook("prompt", {"session_id": "s2", "prompt": "q2"}); hook("prompt", {"session_id": "s2", "prompt": "I don't know"})
    hook("release", {"session_id": "s2", "prompt": "I don't know"})
    rc, out, _ = hook("stop", {"session_id": "s2", "last_assistant_message": "Answer here with several words."})
    check("I-don't-know handled separately", "nothing to compare" in out)
    # POC-05/09 log
    import urllib.request
    rounds = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/rounds"))
    r = rounds[0]
    check("POC-05/09 round fully logged", all(r[k] for k in ("prompt", "user_answer", "claude_answer", "note",
          "t_prompt", "t_answer", "t_release", "t_claude_done", "t_note")))
    check("note rate", json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/stats"))["note_rate"] >= 0.5)
finally:
    srv.terminate()
# note written by Claude (default mode): service asks Claude, then stores Claude's reply as the note
PORT2 = "8798"
env2 = dict(env, DECIDE_FIRST_URL=f"http://127.0.0.1:{PORT2}")
srv2 = subprocess.Popen([sys.executable, os.path.join(ROOT, "service", "server.py")],
    env=dict(env2, DECIDE_FIRST_PORT=PORT2, DECIDE_FIRST_DB=tempfile.mktemp(suffix=".db"), DECIDE_FIRST_NOTE="claude"),
    stdout=subprocess.DEVNULL)
time.sleep(1)
try:
    import urllib.request
    C = {"session_id": "c1"}
    hook("prompt", {**C, "prompt": "What is a black hole?"}, env2)
    hook("prompt", {**C, "prompt": "a hole in the ground"}, env2)
    rc, _, err = hook("release", {**C, "prompt": "x"}, env2)
    rc, out, _ = hook("stop", {**C, "last_assistant_message": "A black hole is a region of space."}, env2)
    reason = json.loads(out)["reason"]
    check("claude-mode: Claude asked to write the note with user's answer + judge instructions",
          "a hole in the ground" in reason and "Where you were wrong" in reason and "130 words" in reason)
    rc, out, _ = hook("stop", {**C, "stop_hook_active": True,
                               "last_assistant_message": "Comparison note\nWhere you were right: -"}, env2)
    r = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT2}/rounds"))[0]
    check("claude-mode: Claude's note stored, no loop", out.strip() == "" and r["note"].startswith("Comparison note"))
finally:
    srv2.terminate()
# POC-10: service offline
dead = dict(env, DECIDE_FIRST_URL="http://127.0.0.1:1")
for cmd, p in (("prompt", {"session_id": "x", "prompt": "hi"}), ("release", {"session_id": "x", "prompt": "hi"}),
               ("stop", {"session_id": "x", "last_assistant_message": "a"})):
    rc, out, err = hook(cmd, p, dead)
    check(f"POC-10 offline {cmd}: silent, exit 0", rc == 0 and not out.strip() and not err.strip())
sys.exit(0 if ok else 1)
