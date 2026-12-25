from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.system_tools import is_internal


def test_agent_bookkeeping_is_not_searched(tmp_path):
    root = Workspace(tmp_path).root
    assert is_internal(root / ".agent_updates" / "a.log", root)
    assert not is_internal(root / "src" / "a.log", root)


def test_short_rate_limit_mid_task_waits_instead_of_switching():
    from my_ai_agent.core.models.base import ModelResponse
    from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState
    from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError

    calls = []

    class Limited:
        name = "groq"

        def generate(self, request):
            calls.append(1)
            if len(calls) == 1:
                raise ProviderRequestError("HTTP 429", status_code=429, retry_after=0.01)
            return ModelResponse("ok", "groq", "m")

    primary = Candidate(key="groq", model="m", provider=Limited())
    router = ProviderRouter([primary], state=RouterState())
    history = [{"role": "user", "content": "x"}, {"role": "tool", "content": "y", "tool_call_id": "1"}]
    assert router.generate(history).response.content == "ok" and len(calls) == 2
