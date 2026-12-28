"""Coding-job tools. start/stop need a confirmation tap; the model can only queue them."""
from pathlib import Path

from .. import jobs, permissions
from . import Tool, ToolError, register

if jobs.enabled():
    def start_job(project: str, agent: str, prompt: str) -> str:
        if (where := jobs.load_projects().get(project)) and (rule := permissions.freedom.blocks_folder(Path(where).expanduser())):
            raise ToolError(permissions.freedom.refused(rule))
        try:
            j = jobs.create_job(project, agent, prompt)
        except ValueError as e:
            raise ToolError(str(e))
        return f"Started job #{j['id']} on branch {j['branch']} in project {project}. Check its logs in Settings → Coding jobs."

    def stop_job(job_id: int) -> str:
        try:
            return jobs.stop_job(job_id)
        except ValueError as e:
            raise ToolError(str(e))

    def job_status(job_id: int) -> str:
        try:
            return jobs.status_text(job_id)
        except ValueError as e:
            raise ToolError(str(e))

    def job_logs(job_id: int) -> str:
        try:
            return jobs.logs(job_id)
        except ValueError as e:
            raise ToolError(str(e))

    def list_jobs() -> str:
        return jobs.list_text()

    def list_projects() -> str:
        items = jobs.list_projects()
        if not items:
            return "No coding projects are on the allowlist yet. Add one in Settings → Coding jobs."
        return "\n".join(f"- {p['name']}: {p['path']}" for p in items)

    def start_new_project(name: str, path: str, description: str, files: list[str],
                          agent: str, prompt: str) -> str:
        try:
            j = jobs.create_project_job(name, path, description, files, agent, prompt)
        except ValueError as e:
            raise ToolError(str(e))
        return (f"Created {j['worktree']} and started job #{j['id']} with {agent}. "
                "Check Settings → Coding jobs for logs.")

    register(Tool(
        name="start_new_project",
        description="Create a brand-new project folder and start a coding job in it. Use this when "
                    "the user asks for a new folder, project or script that is not on the allowlist "
                    "yet: use start_job only for an existing allowlisted project. The folder must "
                    "not exist and must be under the user's home folder (for example "
                    "~/Desktop/test-folder). This always needs a confirmation tap; the card shows "
                    "the folder, planned files, agent and description.",
        parameters={"type": "object", "properties": {
            "name": {"type": "string", "description": "Short project name (lowercase letters, digits, hyphens)"},
            "path": {"type": "string", "description": "New folder path under home; it must not exist"},
            "description": {"type": "string", "description": "One or two sentences about what the project is"},
            "files": {"type": "array", "items": {"type": "string"},
                      "description": "Planned file names/paths, e.g. ['test_script.py', 'README.md']"},
            "agent": {"type": "string", "enum": jobs.agent_names() or ["claude"]},
            "prompt": {"type": "string", "description": "What the coding agent should build"},
        }, "required": ["name", "path", "description", "files", "agent", "prompt"]},
        handler=start_new_project,
        status="Starting a new project",
        needs_confirmation=True,
        summarize=lambda a, r: f"New project {a.get('path', '')} ({a.get('agent', '?')})"
                                if not r.startswith("Error") else "",
    ))

    register(Tool(
        name="start_job",
        description="Start a coding job with Claude Code, OpenCode or Cerys in an allowlisted project. It creates a fresh git worktree and branch. This always needs a confirmation tap in the app; it is never started directly from model output.",
        parameters={"type": "object", "properties": {
            "project": {"type": "string", "description": "Project name from list_projects"},
            "agent": {"type": "string", "enum": jobs.agent_names() or ["claude"]},
            "prompt": {"type": "string", "description": "What the coding agent should do"},
        }, "required": ["project", "agent", "prompt"]},
        handler=start_job,
        status="Starting a coding job",
        needs_confirmation=True,
        summarize=lambda a, r: f"Started coding job in {a.get('project', '')}" if not r.startswith("Error") else "",
    ))

    register(Tool(
        name="stop_job",
        description="Stop a running coding job. This needs a confirmation tap in the app.",
        parameters={"type": "object", "properties": {
            "job_id": {"type": "integer", "description": "Job number from list_jobs"},
        }, "required": ["job_id"]},
        handler=stop_job,
        status="Stopping a coding job",
        needs_confirmation=True,
        always_confirm=True,
        summarize=lambda a, r: r if not r.startswith("Error") else "",
    ))

    register(Tool(
        name="job_status",
        description="Check one coding job: status, project, agent and branch.",
        parameters={"type": "object", "properties": {
            "job_id": {"type": "integer"},
        }, "required": ["job_id"]},
        handler=job_status,
        status="Checking a coding job",
    ))

    register(Tool(
        name="job_logs",
        description="Read the latest log output from a coding job (truncated).",
        parameters={"type": "object", "properties": {
            "job_id": {"type": "integer"},
        }, "required": ["job_id"]},
        handler=job_logs,
        status="Reading job logs",
        summarize=lambda a, r: f"Read job #{a.get('job_id', '')} logs",
    ))

    register(Tool(
        name="list_jobs",
        description="List recent coding jobs and their status.",
        parameters={"type": "object", "properties": {}},
        handler=list_jobs,
        status="Listing coding jobs",
    ))

    register(Tool(
        name="list_projects",
        description="List the project folders the user has allowed coding jobs in.",
        parameters={"type": "object", "properties": {}},
        handler=list_projects,
        status="Listing allowed projects",
    ))
