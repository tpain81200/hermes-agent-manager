#!/usr/bin/env python3
"""A stand-in for `claude -p --input-format stream-json --output-format stream-json ...` used by the unit
tests. It speaks the same line protocol (control_request/control_response, stream_event, assistant, user,
command_lifecycle, system/task_*, result) closely enough to exercise the process manager.

Behaviour is driven by the text of each user message:
  "TOOL <cmd>"   ask for permission (can_use_tool) to run Bash <cmd>, then report allow/deny in the reply
  "SLOW"         take 30 s unless interrupted
  "SUBAGENT"     start a sub-agent task that runs until stop_task (or 30 s)
  anything else  reply "echo: <text>"
Env: FAKE_CLAUDE_LOG=<file>  append every received line;  FAKE_CLAUDE_FORK=1  report a different session id;
     FAKE_CLAUDE_CRASH=1  exit(3) right after initialize;
     FAKE_CLAUDE_NO_SENDNOW=1  do not advertise interrupt_send_now_v1 (an older CLI).
"""
import json
import os
import sys
import threading
import time
import uuid

args = sys.argv[1:]
sid = None
for flag in ("--resume", "--session-id"):
    if flag in args:
        sid = args[args.index(flag) + 1]
mode = args[args.index("--permission-mode") + 1] if "--permission-mode" in args else "default"
if os.environ.get("FAKE_CLAUDE_FORK"):
    sid = str(uuid.uuid4())
logf = os.environ.get("FAKE_CLAUDE_LOG")
out_lock = threading.Lock()
pending = {}          # request_id -> threading.Event / response
interrupt = threading.Event()
stop_tasks = set()
queue = []
qlock = threading.Condition()
cost = [0.0]


def out(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def log(line):
    if logf:
        with open(logf, "a") as fh:
            fh.write(line.rstrip("\n") + "\n")


def ask(request, timeout=3600):
    rid = str(uuid.uuid4())
    ev = threading.Event()
    pending[rid] = {"ev": ev}
    out({"type": "control_request", "request_id": rid, "request": request})
    ev.wait(timeout)
    return pending.pop(rid).get("resp")


def assistant(text, msg_id=None):
    msg_id = msg_id or "msg_" + uuid.uuid4().hex[:10]
    out({"type": "stream_event", "event": {"type": "message_start", "message": {"id": msg_id}}, "parent_tool_use_id": None, "session_id": sid})
    out({"type": "stream_event", "event": {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}, "parent_tool_use_id": None, "session_id": sid})
    for i in range(0, len(text), 4):
        out({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text[i:i + 4]}}, "parent_tool_use_id": None, "session_id": sid})
    out({"type": "assistant", "uuid": str(uuid.uuid4()), "session_id": sid, "parent_tool_use_id": None,
         "message": {"id": msg_id, "role": "assistant", "model": "fake-model", "content": [{"type": "text", "text": text}]}})
    out({"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}, "parent_tool_use_id": None, "session_id": sid})
    out({"type": "stream_event", "event": {"type": "message_stop"}, "parent_tool_use_id": None, "session_id": sid})


def result(text, subtype="success", is_error=False):
    cost[0] += 0.01
    out({"type": "result", "subtype": subtype, "is_error": is_error, "result": text, "session_id": sid,
         "total_cost_usd": cost[0], "duration_ms": 5, "num_turns": 1,
         "usage": {"input_tokens": 10, "output_tokens": 5}, "modelUsage": {"fake": {"contextWindow": 200000}}})


def run_turn(msg):
    u = msg.get("uuid")
    content = msg["message"]["content"]
    text = content if isinstance(content, str) else " ".join(b.get("text", "") for b in content if b.get("type") == "text")
    images = 0 if isinstance(content, str) else sum(1 for b in content if b.get("type") == "image")
    out({"type": "command_lifecycle", "command_uuid": u, "state": "started"})
    out({"type": "user", "uuid": u, "isReplay": True, "session_id": sid, "parent_tool_use_id": None, "message": {"role": "user", "content": content}})
    interrupt.clear()
    if text.startswith("TOOL "):
        cmd = text[5:]
        tid = "toolu_" + uuid.uuid4().hex[:8]
        out({"type": "assistant", "uuid": str(uuid.uuid4()), "session_id": sid, "parent_tool_use_id": None,
             "message": {"id": "msg_t", "role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": cmd}}]}})
        resp = ask({"subtype": "can_use_tool", "tool_name": "Bash", "display_name": "Bash", "input": {"command": cmd, "description": "run it"},
                    "description": "run it", "tool_use_id": tid, "decision_reason": "fake classifier says ask"})
        behavior = (resp or {}).get("response", {}).get("behavior") if resp else "none"
        if behavior == "allow":
            out({"type": "user", "uuid": str(uuid.uuid4()), "session_id": sid, "parent_tool_use_id": None,
                 "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ran: " + cmd}]}})
        else:
            out({"type": "user", "uuid": str(uuid.uuid4()), "session_id": sid, "parent_tool_use_id": None,
                 "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "is_error": True,
                                                            "content": (resp or {}).get("response", {}).get("message", "denied")}]}})
        assistant(f"tool {behavior}")
        result(f"tool {behavior}")
    elif text == "DEEP":
        with out_lock:
            sys.stdout.write("[" * 200000 + "]" * 200000 + "\n")
            sys.stdout.flush()
        assistant("survived")
        result("survived")
    elif text == "SLOW":
        for _ in range(300):
            if interrupt.is_set():
                break
            time.sleep(0.1)
        if interrupt.is_set():
            out({"type": "user", "uuid": str(uuid.uuid4()), "session_id": sid, "parent_tool_use_id": None,
                 "message": {"role": "user", "content": [{"type": "text", "text": "[Request interrupted by user]"}]}})
            result("", subtype="error_during_execution", is_error=True)
        else:
            assistant("slow done")
            result("slow done")
    elif text == "SUBAGENT":
        tid = "task1"
        out({"type": "system", "subtype": "task_started", "task_id": tid, "tool_use_id": "toolu_sub", "description": "Investigate things",
             "subagent_type": "general-purpose", "task_type": "local_agent", "session_id": sid})
        for i in range(300):
            if tid in stop_tasks or interrupt.is_set():
                break
            if i % 5 == 0:
                out({"type": "system", "subtype": "task_progress", "task_id": tid, "description": "Investigate things",
                     "usage": {"total_tokens": 100 + i, "tool_uses": i // 5, "duration_ms": i * 100}, "last_tool_name": "Read"})
            time.sleep(0.1)
        out({"type": "system", "subtype": "task_notification", "task_id": tid, "status": "stopped" if tid in stop_tasks else "completed",
             "summary": "sub-agent summary", "session_id": sid})
        assistant("subagent finished")
        result("subagent finished")
    else:
        assistant(f"echo: {text}" + (f" [{images} image]" if images else ""))
        result(f"echo: {text}")
    out({"type": "command_lifecycle", "command_uuid": u, "state": "completed"})


def worker():
    while True:
        with qlock:
            while not queue:
                qlock.wait()
            msg = queue.pop(0)
        if msg is None:
            return
        run_turn(msg)


def handle_control(m):
    rid = m["request_id"]
    req = m["request"]
    st = req.get("subtype")
    resp = {}
    if st == "initialize":
        resp = {"commands": []}
        out({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": resp}})
        if os.environ.get("FAKE_CLAUDE_CRASH"):
            sys.stderr.write("fake crash\n")
            sys.stderr.flush()
            os._exit(3)
        out({"type": "system", "subtype": "init", "session_id": sid, "model": "fake-model", "permissionMode": mode, "cwd": os.getcwd(),
             "capabilities": [] if os.environ.get("FAKE_CLAUDE_NO_SENDNOW") else ["interrupt_receipt_v1", "interrupt_send_now_v1"]})
        return
    if st == "interrupt" and req.get("send_now") is True:
        # Send now: only a waiting user message counts; the running turn is ended for it and it runs next, FIRST.
        target = req.get("message_uuid")
        with qlock:
            waiting = [q for q in queue if q is not None and (not target or q.get("uuid") == target)]
            if waiting:
                queue[:] = waiting[:1] + [q for q in queue if q is not waiting[0]]
        if waiting:
            interrupt.set()
        resp = {"still_queued": [], "send_now": "stopped" if waiting else "nothing_waiting"}
    elif st == "interrupt":
        interrupt.set()
        with qlock:
            queue[:] = [q for q in queue if q is None]
        resp = {"still_queued": []}
    elif st == "remote_control":
        if req.get("enabled"):
            resp = {"session_url": "https://claude.ai/code/session_fake123", "connect_url": "https://claude.ai/code?environment=env_fake",
                    "environment_id": "env_fake", "bridge_session_id": "session_fake123"}
            out({"type": "system", "subtype": "bridge_state", "state": "connected", "session_id": sid})
        else:
            resp = {}
            out({"type": "system", "subtype": "bridge_state", "state": "off", "session_id": sid})
    elif st == "stop_task":
        stop_tasks.add(req.get("task_id"))
    elif st == "get_context_usage":
        resp = {"totalTokens": 1234, "maxTokens": 200000, "percentage": 1}
    elif st == "set_permission_mode":
        resp = {"mode": req.get("mode")}
    elif st == "cancel_async_message":
        target = req.get("message_uuid")
        with qlock:
            before = len(queue)
            queue[:] = [q for q in queue if q is None or q.get("uuid") != target]
            ok = len(queue) < before
        if ok:
            out({"type": "command_lifecycle", "command_uuid": target, "state": "cancelled"})
        resp = {"cancelled": ok}
    else:
        out({"type": "control_response", "response": {"subtype": "error", "request_id": rid, "error": f"unsupported {st}"}})
        return
    out({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": resp}})


def main():
    um = os.umask(0)
    os.umask(um)
    if logf:
        log(json.dumps({"start": {"argv": sys.argv[1:], "cwd": os.getcwd(), "env_keys": sorted(os.environ), "umask": um,
                                  "scrub": os.environ.get("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB")}}))
    threading.Thread(target=worker, daemon=True).start()
    for line in sys.stdin:
        log(line)
        try:
            m = json.loads(line)
        except ValueError:
            continue
        t = m.get("type")
        if t == "control_request":
            threading.Thread(target=handle_control, args=(m,), daemon=True).start()
        elif t == "control_response":
            r = m.get("response", {})
            p = pending.get(r.get("request_id"))
            if p:
                p["resp"] = r
                p["ev"].set()
        elif t == "user":
            out({"type": "command_lifecycle", "command_uuid": m.get("uuid"), "state": "queued"})
            with qlock:
                queue.append(m)
                qlock.notify()
    with qlock:
        queue.append(None)
        qlock.notify()
    time.sleep(0.2)


if __name__ == "__main__":
    main()
