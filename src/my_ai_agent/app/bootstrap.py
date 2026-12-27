from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from my_ai_agent.app.services import ConversationService
from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.application.task_manager import TaskManager
from my_ai_agent.core.models.registry import ProviderRegistry
from my_ai_agent.core.security.permissions import PermissionPolicy
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.automation import (
    AutomationStore, CreateAutomationTool, DeleteAutomationTool, ListAutomationsTool,
)
from my_ai_agent.core.tools.app_source import ListAppSourceTool, ReadAppSourceTool, SearchAppSourceTool
from my_ai_agent.core.tools.browser_tool import BrowsePageTool, BrowserActionTool, InteractiveBrowserSession
from my_ai_agent.core.tools.desktop_tools import (
    CaptureScreenshotTool, ClipboardTool, DesktopControlState, DesktopInputTool, ListWindowsTool, OpenTargetTool,
)
from my_ai_agent.core.tools.document_tools import ReadDocumentTool
from my_ai_agent.core.tools.execution import ToolExecutionService
from my_ai_agent.core.tools.fs_tools import (
    CodeOutlineTool, CopyMoveRenameTool, GitInspectTool, GlobFilesTool, GrepFilesTool,
    PatchFileTool, ReadFileRangeTool, ReadImageTool, RepoMapTool, TrashFileTool, VerifyProjectTool,
)
from my_ai_agent.core.tools.mcp_client import McpCallTool, McpListServersTool, McpManager
from my_ai_agent.core.tools.web_tools import FetchUrlTool, WebSearchTool
from my_ai_agent.core.tools.git_checkpoint import GitCheckpointManager
from my_ai_agent.core.tools.memory_skills import (
    ListSkillsTool, MemoryStore, ReadSkillTool, RecallMemoryTool, SaveMemoryTool, SaveSkillTool, SkillLibrary,
)
from my_ai_agent.core.tools.plan_tool import UpdatePlanTool
from my_ai_agent.core.tools.registry import ToolRegistry
from my_ai_agent.core.tools.self_upgrade import (
    PrepareSelfUpgradeTool, ReplaceInUpgradeFileTool, ValidateAndPackageUpgradeTool, WriteUpgradeFileTool,
)
from my_ai_agent.core.tools.shell_tool import (
    BackgroundTaskManager, ReadBackgroundTaskTool, RunCommandTool, StartBackgroundTaskTool, StopBackgroundTaskTool,
)
from my_ai_agent.core.tools.system_operations import OpenApplicationTool, RunWorkspaceCommandTool
from my_ai_agent.core.tools.system_tools import FindWorkspaceFilesTool, InspectSystemTool, ListProcessesTool
from my_ai_agent.core.tools.workspace_tools import (
    CreateDirectoryTool, FileInfoTool, ListFilesTool, ReadFileTool, SearchFilesTool, WriteFileTool,
)
from my_ai_agent.infrastructure.persistence.sqlite_store import SQLiteStore


@dataclass(slots=True)
class ApplicationServices:
    workspace: Workspace
    permissions: PermissionPolicy
    tools: ToolRegistry
    providers: ProviderRegistry
    events: EventBus
    tasks: TaskManager
    conversations: ConversationService
    store: SQLiteStore
    tool_execution: ToolExecutionService
    desktop_control: DesktopControlState
    shell_tool: RunCommandTool
    plan_tool: UpdatePlanTool
    checkpoints: GitCheckpointManager
    memory_store: MemoryStore
    skill_library: SkillLibrary
    mcp_manager: McpManager
    automations: AutomationStore
    bg_tasks: BackgroundTaskManager
    browser_session: InteractiveBrowserSession


def build_services(workspace_root: str | Path, database_path: str | Path | None = None) -> ApplicationServices:
    """Build application services without starting UI or making network calls."""
    workspace = Workspace(workspace_root)
    db_path = Path(database_path) if database_path else workspace.root / ".agent_data" / "agent.sqlite3"
    store = SQLiteStore(db_path)
    events = EventBus()
    events.subscribe("*", store.append_event)
    desktop_control = DesktopControlState(enabled=False)  # OFF by default
    shell_tool = RunCommandTool(workspace)
    bg_tasks = BackgroundTaskManager()
    mcp_manager = McpManager(workspace.root / ".agent_data" / "mcp_servers.json")
    automations = AutomationStore(workspace.root / ".agent_data" / "automations.db")
    browser_session = InteractiveBrowserSession(workspace.root / ".agent_data" / "browser_profile")
    plan_tool = UpdatePlanTool(events)
    checkpoints = GitCheckpointManager(workspace.root)
    memory_store = MemoryStore(workspace.root)
    skill_library = SkillLibrary(workspace.root)
    sandbox_dir = workspace.root / ".agent_sandbox"
    tools = ToolRegistry()
    for tool in (
        # Workspace & Codex-style file tools
        ListFilesTool(workspace), ReadFileTool(workspace), ReadFileRangeTool(workspace), ReadImageTool(workspace),
        ReadDocumentTool(workspace), CodeOutlineTool(workspace), RepoMapTool(workspace), GitInspectTool(workspace),
        VerifyProjectTool(workspace),
        PatchFileTool(workspace), GlobFilesTool(workspace), GrepFilesTool(workspace),
        CopyMoveRenameTool(workspace), TrashFileTool(workspace),
        SearchFilesTool(workspace), FileInfoTool(workspace), CreateDirectoryTool(workspace), WriteFileTool(workspace),
        # Web search, fetch & Chrome/Edge browser automation (headless + interactive CDP)
        WebSearchTool(), FetchUrlTool(), BrowsePageTool(workspace), BrowserActionTool(workspace, browser_session),
        # MCP client & scheduled automations
        McpListServersTool(mcp_manager), McpCallTool(mcp_manager),
        CreateAutomationTool(automations), ListAutomationsTool(automations), DeleteAutomationTool(automations),
        # Shell, background tasks, planning, memory & self-improving skills
        shell_tool, StartBackgroundTaskTool(workspace, bg_tasks),
        ReadBackgroundTaskTool(bg_tasks), StopBackgroundTaskTool(bg_tasks),
        plan_tool,
        SaveMemoryTool(workspace), RecallMemoryTool(workspace),
        SaveSkillTool(workspace), ListSkillsTool(workspace), ReadSkillTool(workspace),
        InspectSystemTool(), ListProcessesTool(), FindWorkspaceFilesTool(workspace),
        OpenApplicationTool(workspace), RunWorkspaceCommandTool(workspace),
        # Opt-in desktop automation tools (disabled until user enables Desktop Control)
        ListWindowsTool(desktop_control), CaptureScreenshotTool(workspace, desktop_control),
        ClipboardTool(desktop_control), OpenTargetTool(workspace, desktop_control),
        DesktopInputTool(desktop_control),
        # Self-upgrade tools
        PrepareSelfUpgradeTool(workspace), WriteUpgradeFileTool(workspace), ReplaceInUpgradeFileTool(workspace),
        ListAppSourceTool(workspace), SearchAppSourceTool(workspace), ReadAppSourceTool(workspace),
        ValidateAndPackageUpgradeTool(workspace),
    ):
        tools.register(tool)
    permissions = PermissionPolicy()
    return ApplicationServices(
        workspace=workspace,
        permissions=permissions,
        tools=tools,
        providers=ProviderRegistry(),
        events=events,
        tasks=TaskManager(events, store),
        conversations=ConversationService(store, events),
        store=store,
        tool_execution=ToolExecutionService(tools, permissions, events, sandbox_root=sandbox_dir),
        desktop_control=desktop_control,
        shell_tool=shell_tool,
        plan_tool=plan_tool,
        checkpoints=checkpoints,
        memory_store=memory_store,
        skill_library=skill_library,
        mcp_manager=mcp_manager,
        automations=automations,
        bg_tasks=bg_tasks,
        browser_session=browser_session,
    )
