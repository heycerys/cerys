"""Made-up Think Tank results for the Activity page's tests, with things in them that must never come out. fill(folder) points Cerys Desktop's readers at them; call it before the server is used. Never the owner's real results."""
import json
import os
from pathlib import Path

HOSTILE = "<img src=x onerror=window.bad=3>"
SECRETS = ("hunter2-raw", "target-person@example.org", "10.9.8.7", "/home/someone/report", "raw tool output", "https://evil.example")
RUN, DEAD, COUNCIL = "20261216-120000-aaaa", "20261217-120000-bbbb", "20261218-120000-c0001"


def fill(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    os.environ.update(CERYS_APP_THINKTANK_ROOT=str(folder / "tank"), THINKTANK_DATA_DIR=str(folder / "tank" / "data"))
    (folder / "tank" / "data").mkdir(parents=True, exist_ok=True)
    from server import cerys_app_api, cerys_app_link
    module = cerys_app_link.cockpit("thinktank_control")

    class Tank(module.DemoThinkTank):              # the shapes the desktop's demo has
        def mods(self):
            return {}
    tank = Tank()
    tank._runs.clear(), tank._ideas.clear(), tank._predictions.clear(), tank._councils.clear()
    tank.add_run(RUN, "small farms", "2026-12-16T12:00:00Z")
    tank._runs[0].update(report_md="/home/someone/report.md", notes=["Read https://example.org/a first"])
    tank._ideas[0].update(title=HOSTILE)
    tank._ideas[0]["critic"]["competitors"][0]["url"] = "https://evil.example/x"
    tank._runs[0]["summary"]["top_ideas"][0]["title"] = HOSTILE
    tank.add_run(DEAD, "harbours", "2026-12-17T12:00:00Z", status="running")
    tank._runs[0].update(stage="critic", progress=60)
    tank._councils.insert(0, {"id": COUNCIL, "idea_id": 1, "idea_title": "Water-report autopilot", "motion": "", "status": "completed",
                              "started_at": "2026-12-18T12:00:00Z", "verdict": "amend", "verdict_detail": {
                                  "verdict": "amend", "label": "Adopt with changes", "headline": "Start with one county",
                                  "reasoning": HOSTILE, "changes": ["Ask ten farms first"], "strongest_for": {"seat": "champion", "point": "The rule is new"},
                                  "strongest_against": {"seat": "advocate", "point": "Meters differ"}, "pragmatist": "Six weeks of work"}})
    cerys_app_api._tank_data.update(root=module.thinktank_root(), data=tank)
