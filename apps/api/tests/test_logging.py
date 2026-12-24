from agentforge.core.logging import redact


def test_redacts_by_key_and_by_value_format():
    event = {
        "api_key": "abc",
        "headers": {"Authorization": "Bearer abcdefghijk"},
        "message": "call failed with key sk-proj-abcdef123456",
        "dsn": "postgresql://user:hunter2@db/app",
        "input_tokens": 12,
        "items": [{"password": "x"}],
    }
    result = redact(event)
    text = str(result)
    for secret in ("abcdefghijk", "sk-proj", "hunter2", "'x'", "'abc'"):
        assert secret not in text
    assert result["input_tokens"] == 12
