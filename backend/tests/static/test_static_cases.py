"""Automated test cases 24 and 25: static analysis.

Both also run in pre-commit and in CI. They are duplicated into the test suite
so that a developer running pytest alone cannot miss an architectural or
credential regression, which on a solo project is the only reviewer there is.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

# The backend project root, which is where pyproject.toml and the lint tools live.
ROOT = Path(__file__).resolve().parents[2]
# The monorepo root, which is where .env.example, compose and .gitignore live.
REPO_ROOT = ROOT.parent


# --------------------------------------------------------------- case 24


def test_case24_the_four_modules_do_not_import_one_another():
    """AC-23 and ADR 0002.

    The binding constraint is that api, scheduler, worker and sender
    communicate only through Postgres. If this check ever fails, the escape
    hatch back to separate containers has closed without anyone deciding to
    close it.
    """
    lint_imports = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run(
        [str(lint_imports)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"import contracts broken:\n{result.stdout}\n{result.stderr}"
    assert "AC-23: the four modules are independent of one another KEPT" in result.stdout


@pytest.mark.parametrize(
    ("module", "forbidden"),
    [
        ("wiser.worker.service", ("wiser.api", "wiser.scheduler", "wiser.sender")),
        ("wiser.sender.service", ("wiser.api", "wiser.scheduler", "wiser.worker")),
        ("wiser.scheduler.service", ("wiser.api", "wiser.sender", "wiser.worker")),
        ("wiser.api.app", ("wiser.scheduler", "wiser.sender", "wiser.worker")),
    ],
)
def test_case24_no_module_source_names_another(module, forbidden):
    """A readable second opinion on the same rule, independent of the tool."""
    import importlib
    import inspect

    source = inspect.getsource(importlib.import_module(module))
    for name in forbidden:
        assert f"import {name}" not in source, f"{module} imports {name}"
        assert f"from {name}" not in source, f"{module} imports from {name}"


def test_case24_only_composition_roots_build_a_concrete_channel():
    """M13. The processing core receives an adapter; it never constructs one."""
    import inspect

    from wiser.scheduler import service as scheduler_service
    from wiser.sender import service as sender_service
    from wiser.worker import handler
    from wiser.worker import service as worker_service

    for module in (worker_service, sender_service, scheduler_service, handler):
        source = inspect.getsource(module)
        assert "TelegramAdapter" not in source
        assert "build_channel" not in source


# --------------------------------------------------------------- case 25


def test_case25_no_credential_is_present_in_any_repository_file():
    """AC-21. Bot token, API keys, passwords, private keys."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "secret_scan.py"), "--root", str(ROOT)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"secret scan failed:\n{result.stdout}\n{result.stderr}"


def test_case25_the_scanner_actually_catches_a_planted_credential():
    """A scanner that cannot fail is not a check.

    The planted samples below are invented, and each line carries the
    scanner's own exemption marker so this file does not trip the very check
    it is testing.
    """
    sys.path.insert(0, str(ROOT / "scripts"))
    from secret_scan import scan_line

    planted = [
        'TOKEN = "8104729301:AAHqWvZzK3mYpLrTsXnB7dQeFgHjKlMnOpQ"',  # secret-scan:allow
        'resend_api_key = "re_abcd1234_WXYZ9876543210"',  # secret-scan:allow
        "-----BEGIN RSA PRIVATE" + " KEY-----",
        'password = "hunter2hunter2"',  # secret-scan:allow
        'AWS_KEY = "AKIA' + 'IOSFODNN7EXAMPL1"',
    ]
    for sample in planted:
        assert scan_line(sample), f"the scanner missed {sample[:30]!r}"

    # And it must not cry wolf over placeholders, field names, or prose.
    benign = [
        "WISER_TELEGRAM_BOT_TOKEN=your-bot-token-here",
        'telegram_bot_token: str = ""',
        "# the bot token is the most sensitive value in the system",
        'TOKEN = "123456:A-REAL-LOOKING-TOKEN-XXXXXXXXXXXXXX"',
        "POSTGRES_PASSWORD=change-me-in-production",
    ]
    for sample in benign:
        assert not scan_line(sample), f"the scanner cried wolf over {sample[:30]!r}"


def test_case25_the_env_example_contains_no_real_values():
    """The one file that names every secret must hold none of them."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from secret_scan import scan_line

    example = REPO_ROOT / ".env.example"
    assert example.exists(), ".env.example is the documented template"
    for number, line in enumerate(example.read_text().splitlines(), start=1):
        assert not scan_line(line), f".env.example:{number} looks like a real credential"


def test_case25_the_gitignore_covers_the_env_file():
    result = subprocess.run(
        ["git", "check-ignore", "-v", ".env"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, ".env must be gitignored"


def test_no_log_call_collides_with_a_reserved_record_attribute():
    """logging raises KeyError when an extra shadows a LogRecord attribute.

    This only fires on the code path that logs, so it can sit undiscovered in
    a shutdown handler until the day it runs. A static sweep is cheaper than
    waiting for that day.
    """
    import ast
    import logging

    reserved = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
        "message",
        "asctime",
        "taskName",
    }

    collisions = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg != "extra" or not isinstance(keyword.value, ast.Dict):
                    continue
                for key in keyword.value.keys:
                    if isinstance(key, ast.Constant) and key.value in reserved:
                        collisions.append(f"{path.relative_to(ROOT)}:{node.lineno}: {key.value!r}")

    assert not collisions, "log extras shadow reserved LogRecord attributes: " + ", ".join(
        collisions
    )
