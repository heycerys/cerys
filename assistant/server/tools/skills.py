"""load_skill and save_skill (server/skills.py). Saving always waits for their tap, in trust mode too: a skill is an instruction that lasts, and a page she
read must not be able to leave one."""
from .. import skills
from . import Tool, ToolError, register


def _redact(text: str) -> str:
    from ..memory import _redact as clean            # here, because memory.py imports this package
    return clean(text)


def load_skill(name: str, arguments: str = "") -> str:
    try:
        return skills.store().text(name, "phone", arguments)
    except skills.Refused as e:
        raise ToolError(str(e))


def save_skill(name: str, description: str, instructions: str, _shown: dict | None = None) -> str:
    try:
        saved = skills.store().save(name, _redact(description), _redact(instructions))
    except (skills.Refused, OSError) as e:
        raise ToolError(str(e))
    return f"Saved the skill '{saved.name}'. They can use it with /{saved.name} on the phone and in both Repls."


def _question(args: dict) -> dict:
    try:
        name, description, text = skills.rules.Store.check(args.get("name", ""), args.get("description", ""), args.get("instructions", ""))
    except skills.Refused as e:
        raise ToolError(str(e))
    was = skills.store().all().get(name)
    return {"question": f"{'Replace your skill' if was and was.source == 'user' else 'Keep a new skill'} '{name}'? She will follow it from now on.\n\nWhen: {_redact(description)}\n\n{_redact(text)}", "version": ""}


register(Tool(
    name="load_skill",
    description="Load a skill's instructions by its name from your list of skills, as soon as a task fits it. Then follow them.",
    parameters={"type": "object", "properties": {"name": {"type": "string", "description": "Its name from the list."}}, "required": ["name"]},
    handler=load_skill,
    status="Reading a skill",
    summarize=lambda a, r: f"With the skill {a.get('name', '')}"[:80],
))
register(Tool(
    name="save_skill",
    description="Keep a skill: instructions you follow later whenever a task fits. New, or a new version of one of theirs. Load skill-maker first. They see the whole text and have to tap yes. "
                "Only when they asked for it or agreed.",
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "description": "Short, like release-notes; they use it as /release-notes."},
        "description": {"type": "string", "description": "What it does and when to use it, in one line with words they would use."},
        "instructions": {"type": "string", "description": "The whole text in Markdown: numbered steps, what must never happen, how to know it worked."},
    }, "required": ["name", "description", "instructions"]},
    handler=save_skill,
    needs_confirmation=True, always_confirm=True,
    ask=_question,
    status="Keeping a skill",
    summarize=lambda a, r: f"Kept the skill {a.get('name', '')}"[:80],
))
