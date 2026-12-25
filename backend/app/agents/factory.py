"""结构化 Agent 的公共装配逻辑。"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from agno.agent import Agent
from agno.models.base import Model
from agno.tools.function import Function
from pydantic import BaseModel

from app.core.config import APP_DIR, StartupError
from app.core.contracts import TextRequest, validate_agent_id
from app.core.observability import configure_agno_logging
from app.models import LocalModel
from app.skills import load_skills
from app.tools import bind_tools

from .runner import ValidatedAgent, ValidatedStreamAgent


@dataclass(frozen=True)
class AgentSpec:
    factory: Callable[..., Agent]
    local_type: type[LocalModel]
    request: type[TextRequest]
    description: str
    json_path: str | None = None
    agui_prefix: str | None = None
    operation: str | None = None


def build_structured_agent(
    model: Model,
    *,
    agent_id: str,
    name: str,
    output_schema: type[BaseModel],
    streaming: bool = False,
    instructions: str | None = None,
    tools: Sequence[Callable | Function] = (),
    skill_names: Sequence[str] = (),
    paged_context: bool = False,
    tool_call_limit: int = 8,
) -> Agent:
    configure_agno_logging()
    validate_agent_id(agent_id)
    if instructions is None:
        try:
            instructions = (APP_DIR / "agents" / agent_id / "prompt.md").read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise StartupError("ENTRY_PROMPT_INVALID", f"{agent_id} 的提示词无法读取") from exc
    if not instructions.strip():
        raise StartupError("ENTRY_PROMPT_INVALID", f"{agent_id} 的提示词不能为空")
    agent_class = ValidatedStreamAgent if streaming else ValidatedAgent
    compression = None
    if paged_context:
        from app.tools.context import PageCompression, read_result_page

        tools = (*tools, read_result_page)
        compression = PageCompression()
    return agent_class(
        id=agent_id,
        name=name,
        model=model,
        instructions=instructions,
        tools=bind_tools(tools, tool_call_limit),
        skills=load_skills(skill_names),
        compression_manager=compression,
        tool_call_limit=tool_call_limit,
        output_schema=output_schema,
        parse_response=not streaming,
        telemetry=False,
    )
