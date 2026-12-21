"""Tests for configuration loading and validation."""

from __future__ import annotations

import pytest

from ninmu.config import Config, ConfigError


def _make_config(
    todo_mcp_url: str = "http://todo:9018/mcp",
    todo_api_token: str | None = "ot-token",
    timezone_name: str = "Europe/Berlin",
    notediscovery_url: str = "http://notediscovery:8000",
    notediscovery_api_key: str | None = "notes-key",
) -> Config:
    """Build a valid baseline Config, overriding fields by name."""
    return Config(
        todo_mcp_url=todo_mcp_url,
        todo_api_token=todo_api_token,
        timezone_name=timezone_name,
        notediscovery_url=notediscovery_url,
        notediscovery_api_key=notediscovery_api_key,
        mcp_auth_token=None,
        list_default_limit=20,
        list_max_limit=100,
    )


def test_valid_config_passes() -> None:
    _make_config().validate()


def test_missing_todo_api_token_fails() -> None:
    config = _make_config(todo_api_token=None)
    with pytest.raises(ConfigError, match="TODO_API_TOKEN"):
        config.validate()


def test_missing_notediscovery_api_key_is_allowed() -> None:
    """NoteDiscovery may run without authentication; the key is optional."""
    config = _make_config(notediscovery_api_key=None)
    config.validate()


def test_missing_todo_mcp_url_fails() -> None:
    with pytest.raises(ConfigError, match="TODO_MCP_URL"):
        _make_config(todo_mcp_url="").validate()


def test_missing_notediscovery_url_fails() -> None:
    with pytest.raises(ConfigError, match="NOTEDISCOVERY_URL"):
        _make_config(notediscovery_url="").validate()
