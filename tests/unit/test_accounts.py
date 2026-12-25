import pytest

from my_ai_agent.core.models.base import ModelResponse
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState
from my_ai_agent.infrastructure.credentials import CredentialStore

HI = [{"role": "user", "content": "hi"}]


class Provider:
    def __init__(self, status=None):
        self.status, self.calls = status, 0

    def generate(self, request):
        self.calls += 1
        if self.status:
            error = RuntimeError("failed")
            error.status_code = self.status
            raise error
        return ModelResponse(content="ok", provider="x", model=request.model)


@pytest.mark.parametrize("auto", [True, False])
def test_rate_limit_moves_to_next_account_and_cools_only_the_first(auto):
    first, second, state = Provider(429), Provider(), RouterState()
    router = ProviderRouter([Candidate("groq", first, "m"), Candidate("groq", second, "m", account="b")],
                            state=state, auto_failover=auto)
    assert router.generate(HI).candidate.account == "b"
    assert state.cooldown.is_cooling("groq") and not state.cooldown.is_cooling("groq:b")
    router.generate(HI)
    assert first.calls == 1 and second.calls == 2


def test_server_error_skips_sibling_accounts():
    sibling, other = Provider(), Provider()
    routed = ProviderRouter([Candidate("groq", Provider(503), "m"),
                             Candidate("groq", sibling, "m", account="b"),
                             Candidate("gemini", other, "m")]).generate(HI)
    assert routed.candidate.key == "gemini" and sibling.calls == 0


class Vault:
    def __init__(self):
        self.data = {}

    def get_password(self, service, user):
        return self.data.get(user)

    def set_password(self, service, user, value):
        self.data[user] = value

    def delete_password(self, service, user):
        del self.data[user]


def test_accounts_are_stored_separately_and_duplicates_rejected():
    store = CredentialStore(Vault())
    store.set("Groq", "main")
    store.add_account("Groq", "work", "k2")
    assert store.accounts("Groq") == [("work", "k2")]
    for name, key in (("x", "main"), ("y", "k2"), ("", "k3")):
        with pytest.raises(ValueError):
            store.add_account("Groq", name, key)
    store.remove_account("Groq", "work")
    assert store.accounts("Groq") == [] and store.get("Groq") == "main"


def test_worker_builds_one_candidate_per_account():
    from my_ai_agent.ui.desktop import AgentWorker

    worker = AgentWorker("Groq", "m", "main", [], accounts={"groq": [("b", "k2")]})
    assert [c.cooldown_id for c in worker._build_candidates()] == ["groq", "groq:b"]
