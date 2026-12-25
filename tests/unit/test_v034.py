import threading
import time

import pytest

from my_ai_agent.core.agent import shrink_old_tool_results
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterCancelled


def test_stop_interrupts_a_slow_model_request():
    class Slow:
        name = "gemini"

        def generate(self, request):
            time.sleep(5)

    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    router = ProviderRouter([Candidate(key="gemini", model="m", provider=Slow())])
    started = time.monotonic()
    with pytest.raises(RouterCancelled):
        router.generate([{"role": "user", "content": "x"}], cancelled=stop)
    assert time.monotonic() - started < 2


def test_only_old_tool_results_are_shortened():
    history = [{"role": "tool", "content": "x" * 3500} for _ in range(4)]
    out = shrink_old_tool_results(history)
    assert len(out[0]["content"]) < 700 and out[-1]["content"] == history[-1]["content"]
    assert len(history[0]["content"]) == 3500


def test_second_account_is_used_at_once_when_the_first_hits_its_limit():
    from my_ai_agent.core.models.base import ModelResponse
    from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError

    class Limited:
        name = "groq"

        def generate(self, request):
            raise ProviderRequestError("HTTP 429", status_code=429, retry_after=20)

    class Free:
        name = "groq"

        def generate(self, request):
            return ModelResponse("ok", "groq", "m")

    router = ProviderRouter([Candidate(key="groq", model="m", provider=Limited()),
                             Candidate(key="groq", model="m", provider=Free(), account="second")])
    history = [{"role": "user", "content": "x"}, {"role": "tool", "content": "y", "tool_call_id": "1"}]
    started = time.monotonic()
    result = router.generate(history)
    assert result.response.content == "ok" and time.monotonic() - started < 2
