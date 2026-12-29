"""Not a test: the real line REPL with a scripted stand-in for her model, for test_repl_live.py to run in a hidden terminal (../../scripts/look.py).
REPL_SCRIPT: a JSON list of steps, {"say": ...} or {"tool": ..., "args": {...}}. What she was sent goes to REPL_LOG, a line each."""
import json
import os
import sys
import time
from pathlib import Path

assert os.environ.get("CERYS_DESK_CONFIG_DIR") and os.environ.get("CERYS_CACHE_DIR") and os.environ.get("CERYS_USER_MEMORY"), "only with throwaway folders"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cerys  # noqa: E402

steps, log = json.loads(os.environ["REPL_SCRIPT"]), open(os.environ["REPL_LOG"], "a", encoding="utf-8")


def model(conversation, _system, on_token=None, on_thinking=None, **_):
    last = [m for m in conversation if not str(m.get("content") or "").startswith(cerys._NOTES_HEAD) or cerys._NOTES_END in m["content"]][-1]      # not her own notes at the end
    log.write(json.dumps(last) + "\n")
    log.flush()
    if on_thinking:
        on_thinking()
    time.sleep(0.15)
    step = steps.pop(0) if steps else {"say": "Nothing more."}
    for word in step.get("say", "").split(" ") if step.get("say") else ():
        on_token(word + " ")
        time.sleep(step.get("pace", 0.01))
    calls = [{"tool": step["tool"], "args": step["args"], "id": f"c{len(steps)}"}] if "tool" in step else []
    return {"content": step.get("say", ""), "tool_calls": calls, "raw_tool_calls": [{"name": c["tool"], "arguments": c["args"], "id": c["id"]} for c in calls], "usage": {"prompt": 900, "completion": 40}}


cerys.llm.chat_with_fallback = model
cerys._require_login = lambda: True
cerys.check_providers = lambda: None
cerys._refresh_model = lambda: cerys.MODEL
sys.argv = ["cerys", *sys.argv[1:]]
sys.exit(cerys.main())
