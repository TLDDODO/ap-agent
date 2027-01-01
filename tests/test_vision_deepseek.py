"""DeepSeek vision wiring. Offline: the OpenAI client is faked."""

from apagent.llm.client import call_model_vision, vision_settings


def test_vision_defaults_reuse_deepseek_key_and_flash_model(monkeypatch):
    monkeypatch.delenv("VISION_PROVIDER", raising=False)
    monkeypatch.delenv("VISION_MODEL", raising=False)
    monkeypatch.delenv("VISION_API_KEY", raising=False)
    monkeypatch.delenv("VISION_BASE_URL", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    cfg = vision_settings()
    assert cfg["provider"] == "deepseek"
    assert cfg["model"] == "deepseek-flash"
    assert cfg["api_key"] == "sk-test"
    assert cfg["base_url"].startswith("https://api.deepseek.com")


def test_deepseek_vision_sends_openai_image_url_blocks(monkeypatch):
    monkeypatch.setenv("VISION_API_KEY", "sk-test")
    monkeypatch.setenv("VISION_MODEL", "deepseek-flash")
    monkeypatch.setenv("VISION_BASE_URL", "https://api.deepseek.com")
    captured = {}

    class _Msg:
        content = '{"ok": true}'

    class _Choice:
        message = _Msg()

    class _Usage:
        prompt_tokens = 11
        completion_tokens = 7

    class _Resp:
        choices = [_Choice()]
        usage = _Usage()

    class _Completions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Resp()

    class _Chat:
        completions = _Completions()

    class _Client:
        def __init__(self, **kwargs):
            captured["ctor"] = kwargs
            self.chat = _Chat()

    monkeypatch.setattr("openai.OpenAI", _Client)
    out = call_model_vision(
        b"fakepng", "image/png", "read this", "system", provider="deepseek"
    )
    assert captured["model"] == "deepseek-flash"
    content = captured["messages"][1]["content"]
    assert content[0] == {"type": "text", "text": "read this"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert out["text"] == '{"ok": true}'
    assert out["usage"] == {"input_tokens": 11, "output_tokens": 7}


def test_deepseek_vision_without_key_refuses(monkeypatch):
    monkeypatch.delenv("VISION_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    try:
        call_model_vision(b"x", "image/png", "p", "s", provider="deepseek")
    except ValueError as exc:
        assert "API key" in str(exc) or "DEEPSEEK_API_KEY" in str(exc)
    else:
        raise AssertionError("expected a refusal when no vision key is set")
