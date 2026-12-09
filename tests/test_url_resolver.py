from types import SimpleNamespace

import pytest

from app.services.url_resolver import (
    ExternalUrlError,
    ExternalUrlResolver,
    is_safe_external_action_url,
    normalize_external_url,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://watch.example.test/", "https://watch.example.test"),
        ("http://192.0.2.10:14149/plex/", "http://192.0.2.10:14149/plex"),
        ("https://[2001:db8::5]:8443/media", "https://[2001:db8::5]:8443/media"),
    ],
)
def test_normalize_external_url_supports_hosts_ports_ipv6_and_prefixes(value, expected):
    assert normalize_external_url(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "ftp://watch.example.test",
        "https://user:password@watch.example.test",
        "https://watch.example.test/path?token=secret",
        "https://watch.example.test/#fragment",
        "https://watch.example.test/path with spaces",
        "http:///missing-host",
    ],
)
def test_normalize_external_url_rejects_unsafe_or_malformed_values(value):
    with pytest.raises(ExternalUrlError):
        normalize_external_url(value)


def test_resolver_never_falls_back_to_bind_address():
    resolver = ExternalUrlResolver(
        SimpleNamespace(EXTERNAL_URL="", SERVER_HOST="0.0.0.0", SERVER_PORT=14149)
    )
    assert resolver.build("/auth/simkl") is None


def test_resolver_uses_dashboard_override_and_encodes_query_parameters():
    settings = SimpleNamespace(get_external_url_override=lambda: "https://watch.example.test/plex/")
    resolver = ExternalUrlResolver(SimpleNamespace(EXTERNAL_URL="http://127.0.0.1:8080"), settings)
    assert resolver.build("/auth", query={"user": "name &+user"}) == (
        "https://watch.example.test/plex/auth?user=name+%26%2Buser"
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://watch.example.test/auth?user=partner", True),
        ("/auth", False),
        ("javascript:alert(1)", False),
        ("https://user:pass@watch.example.test/auth", False),
        ("https://watch.example.test/auth#fragment", False),
    ],
)
def test_action_url_validation(value, expected):
    assert is_safe_external_action_url(value) is expected

