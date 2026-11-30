import json
from importlib.util import find_spec

import httpx


def test_adapts_text_with_deepseek_v4_flash_and_safety_prompt() -> None:
    try:
        spec = find_spec("myvoice.deepseek")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the DeepSeek adapter module must exist"

    from myvoice.deepseek import DeepSeekAdapter

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://api.deepseek.com/chat/completions"
        assert request.headers["authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        assert payload["model"] == "deepseek-v4-flash"
        assert payload["thinking"] == {"type": "disabled"}
        assert payload["temperature"] == 0.2
        assert "Ceará" in payload["messages"][1]["content"]
        assert "sem caricatura" in payload["messages"][0]["content"].lower()
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Tô chegando já, pode deixar."}}]},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = DeepSeekAdapter(api_key="test-key", client=client)
        result = adapter.adapt(state_code="CE", text="Estou chegando em breve.")

    assert result == "Tô chegando já, pode deixar."
    assert adapter.model == "deepseek-v4-flash"


def test_only_closes_http_clients_owned_by_the_adapter() -> None:
    from myvoice.deepseek import DeepSeekAdapter

    injected_client = httpx.Client(transport=httpx.MockTransport(lambda _request: None))
    adapter = DeepSeekAdapter(api_key="test-key", client=injected_client)
    adapter.close()
    assert injected_client.is_closed is False
    injected_client.close()

    owned_adapter = DeepSeekAdapter(api_key="test-key")
    owned_adapter.close()
    assert owned_adapter._client.is_closed is True


def test_reports_missing_credentials_without_making_a_request() -> None:
    import pytest

    from myvoice.deepseek import DeepSeekAdapter, RegionalAdaptationError

    adapter = DeepSeekAdapter(api_key=None)

    assert adapter.available is False
    with pytest.raises(RegionalAdaptationError, match="DEEPSEEK_API_KEY"):
        adapter.adapt(state_code="CE", text="Texto")


def test_turns_provider_failures_into_a_safe_application_error() -> None:
    import pytest

    from myvoice.deepseek import DeepSeekAdapter, RegionalAdaptationError

    transport = httpx.MockTransport(lambda _request: httpx.Response(503))
    with httpx.Client(transport=transport) as client:
        adapter = DeepSeekAdapter(api_key="test-key", client=client)
        with pytest.raises(RegionalAdaptationError, match="Não foi possível"):
            adapter.adapt(state_code="BA", text="Texto")


def test_rejects_a_malformed_provider_payload() -> None:
    import pytest

    from myvoice.deepseek import DeepSeekAdapter, RegionalAdaptationError

    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            json={"choices": [{"message": {"content": None}}]},
        )
    )
    with httpx.Client(transport=transport) as client:
        adapter = DeepSeekAdapter(api_key="test-key", client=client)
        with pytest.raises(RegionalAdaptationError, match="Não foi possível"):
            adapter.adapt(state_code="CE", text="Texto")
