from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

import legacy2mcp.cli as cli_module
from legacy2mcp.cli import _cmd_run, main
from legacy2mcp.server import Legacy2McpApp


def _write_config(
    path: Path,
    transport: str = "stdio",
    token_env: str | None = None,
) -> Path:
    base_url = "http" + "://127.0.0.1:8295"
    token_line = f"  token_env: {token_env}\n" if token_env else ""
    path.write_text(
        (
            "server:\n"
            "  name: test-cli-run\n"
            f"  transport: {transport}\n"
            f"{token_line}"
            "adapter:\n"
            "  type: rest\n"
            f"  base_url: {base_url}\n"
            "  operations:\n"
            "    - name: list_items\n"
            "      method: GET\n"
            "      path: /items\n"
        ),
        encoding="utf-8",
    )
    return path


def test_cmd_run_stdio_calls_run_stdio_and_closes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _write_config(tmp_path / "config.yaml", transport="stdio")
    calls = {"run_stdio": 0, "close": 0}

    async def fake_run_stdio(self: Legacy2McpApp) -> None:
        calls["run_stdio"] += 1

    def fake_close(self: Legacy2McpApp) -> None:
        calls["close"] += 1

    monkeypatch.setattr(Legacy2McpApp, "run_stdio", fake_run_stdio)
    monkeypatch.setattr(Legacy2McpApp, "close", fake_close)

    _cmd_run(argparse.Namespace(config=str(cfg), log_level="INFO"))

    assert calls == {"run_stdio": 1, "close": 1}


def test_cmd_run_http_calls_run_http_and_warns_without_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = _write_config(tmp_path / "config.yaml", transport="http")
    calls = {"run_http": 0, "close": 0}

    async def fake_run_http(self: Legacy2McpApp) -> None:
        calls["run_http"] += 1

    def fake_close(self: Legacy2McpApp) -> None:
        calls["close"] += 1

    monkeypatch.setattr(Legacy2McpApp, "run_http", fake_run_http)
    monkeypatch.setattr(Legacy2McpApp, "close", fake_close)

    _cmd_run(argparse.Namespace(config=str(cfg), log_level="INFO"))

    assert calls == {"run_http": 1, "close": 1}
    err = capsys.readouterr().err
    assert "Serving MCP over HTTP at" in err
    assert "warning: no server.token_env is set" in err


def test_cmd_run_http_missing_token_env_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = _write_config(
        tmp_path / "config.yaml",
        transport="http",
        token_env="MISSING_LEGACY2MCP_TOKEN_TEST",
    )
    monkeypatch.delenv("MISSING_LEGACY2MCP_TOKEN_TEST", raising=False)
    calls = {"run_http": 0, "close": 0}

    async def fake_run_http(self: Legacy2McpApp) -> None:
        calls["run_http"] += 1

    def fake_close(self: Legacy2McpApp) -> None:
        calls["close"] += 1

    monkeypatch.setattr(Legacy2McpApp, "run_http", fake_run_http)
    monkeypatch.setattr(Legacy2McpApp, "close", fake_close)

    with pytest.raises(SystemExit) as exc:
        _cmd_run(argparse.Namespace(config=str(cfg), log_level="INFO"))

    assert exc.value.code == 1
    assert calls == {"run_http": 0, "close": 1}
    assert "error:" in capsys.readouterr().err


def test_main_dispatches_subcommands(monkeypatch: pytest.MonkeyPatch) -> None:
    cases = [
        (["run", "--config", "c.yaml"], "_cmd_run"),
        (["inspect", "--config", "c.yaml"], "_cmd_inspect"),
        (["discover", "--html-file", "p.html"], "_cmd_discover"),
        (["demo", "--config", "c.yaml"], "_cmd_demo"),
        (["init", "--local-path", "."], "_cmd_init"),
        (["install-skill"], "_cmd_install_skill"),
    ]
    for argv, handler_name in cases:
        called: list[argparse.Namespace] = []

        def fake_handler(args: argparse.Namespace) -> None:
            called.append(args)

        monkeypatch.setattr(cli_module, handler_name, fake_handler)
        monkeypatch.setattr(sys, "argv", ["legacy2mcp", *argv])
        main()
        assert len(called) == 1
