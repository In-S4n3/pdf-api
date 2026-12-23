"""Tests for authentication helpers."""

import io
import secrets
from contextlib import suppress

import pytest
from fastapi import HTTPException

from app.auth import check_api_key


def test_echo_accepts_bearer_token_when_api_key_is_configured(client, monkeypatch, sample_pdf):
    """Authorization: Bearer should work alongside X-API-Key."""
    monkeypatch.setenv("API_KEY", "secret-token")
    response = client.post(
        "/echo",
        files={"file": ("test.pdf", io.BytesIO(sample_pdf), "application/pdf")},
        headers={"Authorization": "Bearer secret-token"},
    )
    assert response.status_code == 200
    assert response.content == sample_pdf


def test_echo_rejects_missing_token_when_api_key_is_configured(client, monkeypatch, sample_pdf):
    """Configured API_KEY should require a matching credential."""
    monkeypatch.setenv("API_KEY", "secret-token")
    response = client.post(
        "/echo",
        files={"file": ("test.pdf", io.BytesIO(sample_pdf), "application/pdf")},
    )
    assert response.status_code == 401
    assert response.json()["error"] == "X-API-Key header missing"


def test_echo_strict_mode_rejects_unconfigured_api_key(client, monkeypatch, sample_pdf):
    """STRICT_API_KEY should fail closed when the server is misconfigured."""
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.setenv("STRICT_API_KEY", "true")
    response = client.post(
        "/echo",
        files={"file": ("test.pdf", io.BytesIO(sample_pdf), "application/pdf")},
    )
    assert response.status_code == 503
    assert response.json()["error"] == "API key is not configured"


def test_production_rejects_unconfigured_api_key_by_default(client, monkeypatch, sample_pdf):
    """Production must fail closed even when STRICT_API_KEY is omitted."""
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("STRICT_API_KEY", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")

    response = client.post(
        "/v2/echo",
        files={"file": ("test.pdf", io.BytesIO(sample_pdf), "application/pdf")},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "http_error"


def test_development_allows_unconfigured_api_key(client, monkeypatch, sample_pdf):
    """Local development keeps the convenient unauthenticated default."""
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("STRICT_API_KEY", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")

    response = client.post(
        "/v2/echo",
        files={"file": ("test.pdf", io.BytesIO(sample_pdf), "application/pdf")},
    )

    assert response.status_code == 200


def _echo(client, pdf, headers=None):
    return client.post(
        "/v2/echo",
        files={"file": ("test.pdf", io.BytesIO(pdf), "application/pdf")},
        headers=headers,
    )


@pytest.mark.parametrize("key", ["current-key", "next-key"])
@pytest.mark.parametrize("header", ["X-API-Key", "Authorization"])
def test_both_keys_are_accepted_during_a_rotation(client, monkeypatch, sample_pdf, header, key):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("API_KEY", "current-key")
    monkeypatch.setenv("API_KEY_NEXT", " next-key\n")  # trimmed, as API_KEY is
    value = f"Bearer {key}" if header == "Authorization" else key
    assert _echo(client, sample_pdf, {header: value}).status_code == 200


@pytest.mark.parametrize("key", ["wrong", "current-keynext-key", "next-ke", "chavé"])
def test_a_wrong_key_is_refused_during_a_rotation(client, monkeypatch, sample_pdf, key):
    monkeypatch.setenv("API_KEY", "current-key")
    monkeypatch.setenv("API_KEY_NEXT", "next-key")
    assert _echo(client, sample_pdf, {"X-API-Key": key.encode()}).status_code == 401


@pytest.mark.parametrize("next_key", [None, "", " ", "\t\n"])
@pytest.mark.parametrize(
    "headers",
    [
        None,
        {"X-API-Key": ""},
        {"X-API-Key": " "},
        {"X-API-Key": "\t"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer"},
    ],
)
def test_a_blank_next_key_accepts_no_blank_credential(
    client, monkeypatch, sample_pdf, next_key, headers
):
    monkeypatch.setenv("API_KEY", "current-key")
    if next_key is not None:
        monkeypatch.setenv("API_KEY_NEXT", next_key)
    assert _echo(client, sample_pdf, headers).status_code == 401
    assert _echo(client, sample_pdf, {"X-API-Key": "current-key"}).status_code == 200


@pytest.fixture
def compared(monkeypatch):
    """The configured keys each credential was compared with, by the real function."""
    real, seen = secrets.compare_digest, []
    monkeypatch.setattr(secrets, "compare_digest", lambda a, b: seen.append(b) or real(a, b))
    return seen


@pytest.mark.parametrize("next_key", [None, "", " ", "\t\n"])
def test_a_blank_next_key_is_never_compared(monkeypatch, compared, next_key):
    """Below HTTP, where nothing has trimmed the credential."""
    monkeypatch.setenv("API_KEY", "current-key")
    if next_key is not None:
        monkeypatch.setenv("API_KEY_NEXT", next_key)
    for credential in ("", " ", next_key):
        with pytest.raises(HTTPException) as refused:
            check_api_key(credential)
        assert refused.value.status_code == 401
    assert set(compared) == {b"current-key"}


@pytest.mark.parametrize("main_key", [None, "", " "])
def test_the_next_key_alone_opens_nothing(client, monkeypatch, sample_pdf, main_key):
    monkeypatch.setenv("ENVIRONMENT", "production")
    if main_key is not None:
        monkeypatch.setenv("API_KEY", main_key)
    monkeypatch.setenv("API_KEY_NEXT", "next-key")
    assert _echo(client, sample_pdf, {"X-API-Key": "next-key"}).status_code == 503


@pytest.mark.parametrize("key", ["current-key", "next-key", "wrong"])
def test_every_configured_key_is_compared(monkeypatch, compared, key):
    """No early exit: the time taken must not tell which key matched."""
    monkeypatch.setenv("API_KEY", "current-key")
    monkeypatch.setenv("API_KEY_NEXT", "next-key")
    with suppress(HTTPException):
        check_api_key(key)
    assert compared == [b"current-key", b"next-key"]
