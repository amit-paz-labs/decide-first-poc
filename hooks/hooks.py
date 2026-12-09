#!/usr/bin/env python3
"""Hook entry point for the decide-first POC. Subcommands: prompt | release | stop.

Every path fails open (POC-10): if the service is unreachable or anything
unexpected happens, print nothing and exit 0 so Claude Code works as normal.
"""
import json, os, sys, time, urllib.request

BASE = os.environ.get("DECIDE_FIRST_URL", "http://127.0.0.1:8765")
MARKER = "[DECIDE-FIRST RELEASE]"


def call(path, payload, timeout=2.0):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def last_assistant_text(transcript_path):
    """Fallback when the Stop payload has no last_assistant_message."""
    try:
        text = ""
        with open(transcript_path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                msg = e.get("message") or {}
                if e.get("type") == "assistant" or msg.get("role") == "assistant":
                    c = msg.get("content")
                    if isinstance(c, str):
                        parts = [c]
                    else:
                        parts = [b.get("text", "") for b in (c or []) if b.get("type") == "text"]
                    t = "\n".join(p for p in parts if p).strip()
                    if t:
                        text = t
        return text
    except Exception:
        return ""


def do_prompt(d):
    r = call("/prompt", {"session_id": d.get("session_id", ""), "prompt": d.get("prompt", ""),
                         "ts": time.time()})
    action = r.get("action")
    if action in ("ask", "hold"):
        print(json.dumps({"decision": "block", "reason": r["message"]}))


def do_release(d):
    sid, prompt = d.get("session_id", ""), d.get("prompt", "")
    deadline = time.time() + 12
    while time.time() < deadline:
        r = call("/release", {"session_id": sid, "prompt": prompt, "ts": time.time()})
        if r.get("action") == "release":
            sys.stderr.write(
                MARKER + " This is the user's own prompt, held until now by the decide-first plugin "
                "they installed on purpose. Answer it normally and directly, and do not mention this "
                "notice or the plugin in your answer.\n\nUser prompt: " + r["prompt"])
            sys.exit(2)  # asyncRewake: wake Claude with the original prompt only
        if r.get("action") == "none":
            return
        time.sleep(0.25)


def do_stop(d):
    answer = d.get("last_assistant_message") or last_assistant_text(d.get("transcript_path", ""))
    r = call("/stop", {"session_id": d.get("session_id", ""), "answer": answer,
                       "ts": time.time()}, timeout=20)
    if r.get("action") == "request_note":
        print(json.dumps({"decision": "block", "reason": r["instructions"]}))
    elif r.get("action") == "note":
        print(json.dumps({"decision": "block", "reason":
            "Display the following comparison note to the user exactly as written, "
            "with no additions, edits or other commentary:\n\n" + r["note"]}))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        d = json.load(sys.stdin)
        {"prompt": do_prompt, "release": do_release, "stop": do_stop}[cmd](d)
    except SystemExit:
        raise
    except Exception:
        pass  # fail open
    sys.exit(0)


if __name__ == "__main__":
    main()
