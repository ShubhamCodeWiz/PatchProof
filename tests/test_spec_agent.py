import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel


def test_cli_stops_before_fifth_model_request(monkeypatch, tmp_path):
    import logfire

    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(logfire, "configure", lambda **kwargs: None)
    monkeypatch.setattr(logfire, "instrument_pydantic_ai", lambda *args, **kwargs: None)
    import spec_agent

    monkeypatch.setattr(spec_agent, "TARGET_REPO", tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: "Locate app.py")
    requests = []

    async def request(messages, info):
        requests.append(messages)
        return ModelResponse(parts=[ToolCallPart("list_files", {"pattern": "*app.py"})])

    with spec_agent.agent.override(model=FunctionModel(request)):
        with pytest.raises(SystemExit, match="Plan incomplete.*request limit"):
            spec_agent.main()
    assert len(requests) == 4
