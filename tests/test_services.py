import pytest

from zymail.config import Problem, address, website


@pytest.mark.parametrize(
    "value",
    [
        "a@localhost",
        "User <user@example.com>",
        "a@b.com\r\nBcc: victim@evil.com",
        "x@@example.com",
        "a@example.com,b@example.com",
    ],
)
def test_invalid_address(value):
    with pytest.raises(Problem):
        address(value)


@pytest.mark.parametrize(
    "value",
    [
        "file:///etc/passwd",
        "https://127.0.0.1",
        "https://user:pw@example.com",
        "https://example.com?token=123",
        "https://localhost",
    ],
)
def test_invalid_site(value):
    with pytest.raises(Problem):
        website(value)
