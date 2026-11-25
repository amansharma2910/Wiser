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


# --------------------------------------------------- Phase 2 static cases


def test_the_processing_core_never_imports_the_model_or_search_vendor():
    """Model gateway M3 and material researcher M1.

    The same rule as M13 for the channel vendor, and asserted the same way:
    once by the tool, once by reading the source, because the two can fail
    independently and a contract nobody reads is a contract nobody keeps.
    """
    lint_imports = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run(
        [str(lint_imports)], cwd=ROOT, capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, f"import contracts broken:\n{result.stdout}\n{result.stderr}"
    assert "M3: the processing core never imports the model vendor KEPT" in result.stdout
    assert "M1: the processing core never imports the search vendor KEPT" in result.stdout


def test_only_composition_roots_build_a_concrete_vendor_client():
    """The readable second opinion, independent of the tool.

    ``wiser.factories`` is the composition root and is deliberately absent
    from this list: constructing the concrete client is its whole job.
    """
    import inspect

    from wiser.gateway import service as gateway_service
    from wiser.planner import service as planner_service
    from wiser.research import service as research_service
    from wiser.worker import handler
    from wiser.worker import service as worker_service

    for module in (
        gateway_service,
        research_service,
        planner_service,
        handler,
        worker_service,
    ):
        source = inspect.getsource(module)
        assert "OpenRouterClient" not in source, f"{module.__name__} names the model vendor"
        assert "ExaAdapter" not in source, f"{module.__name__} names the search vendor"
        assert "build_model_client" not in source
        assert "build_search_adapter" not in source


def test_the_test_database_truncation_list_covers_every_table():
    """Course planner static case 24.

    ADR 0007 records that nothing detects an omission here: a Phase 2 table
    missing from the truncation list leaks rows between integration tests,
    and the first symptom is a test that passes alone and fails in a suite.
    The list is parsed out of the migrations rather than read from a running
    database, so this check needs no Postgres and runs everywhere.
    """
    import re

    from wiser.repository import ALL_TABLES

    created: set[str] = set()
    dropped: set[str] = set()
    for migration in sorted((ROOT / "migrations" / "versions").glob("*.py")):
        source = migration.read_text()
        created |= set(re.findall(r"create table (?:if not exists )?(\w+)", source))
        dropped |= set(re.findall(r"drop table if exists (\w+)", source))
    tables = created - (dropped - created)

    missing = tables - set(ALL_TABLES)
    assert not missing, f"tables missing from ALL_TABLES: {sorted(missing)}"
    stale = set(ALL_TABLES) - tables
    assert not stale, f"ALL_TABLES names tables no migration creates: {sorted(stale)}"


def test_the_conftest_truncates_through_the_shared_list():
    """A fixture that spelled the list out again would drift from it.

    Read off disk rather than by importing the module: conftest is not an
    importable package from every working directory, and a test that only
    passes under one invocation style is a test that will fail in CI.
    """
    source = (ROOT / "tests" / "conftest.py").read_text()

    assert "ALL_TABLES" in source
    assert "truncate events, timers" not in source, "the hard-coded list is back"


def test_the_suite_ignores_ambient_configuration():
    """A test result that depends on the developer's shell is not a result.

    ``Settings(_env_file=None)`` disables the dotenv file and nothing else, so
    every exported WISER_ variable still reaches every Settings the suite
    builds. Operating Wiser locally requires exporting several of them, which
    is how this was found: nine tests failed for reasons unrelated to the code
    under test. The guard lives in conftest, and this asserts it is still
    there, because removing it would reintroduce a failure that only some
    machines can see.
    """
    source = (ROOT / "tests" / "conftest.py").read_text()

    assert "def pytest_configure" in source
    assert 'name.startswith("WISER_")' in source
    assert "del os.environ[name]" in source
    assert "WISER_TEST_DSN" in source, "the one variable the suite does read"


def test_prompts_are_never_logged_or_emitted():
    """MG-AC-13, the static half.

    The data half is in the integration suite. This catches the call site
    that passes a prompt to a logger, which no amount of scrubbing in the
    telemetry layer would stop from reaching the log.
    """
    import ast

    offenders = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg != "extra" or not isinstance(keyword.value, ast.Dict):
                    continue
                for key in keyword.value.keys:
                    if isinstance(key, ast.Constant) and key.value in {
                        "prompt",
                        "completion",
                        "query",
                        "syllabus",
                        "extract",
                        "concept",
                        "goal",
                    }:
                        offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}: {key.value}")

    assert not offenders, "content reaches a log extra: " + ", ".join(offenders)


def test_no_em_dash_appears_in_the_source():
    """A house rule from CLAUDE.md, and the one most easily broken by a
    model writing user-facing copy."""
    offenders = []
    for root in (ROOT / "src", ROOT / "migrations"):
        for path in sorted(root.rglob("*.py")):
            for number, line in enumerate(path.read_text().splitlines(), start=1):
                if "—" in line:
                    offenders.append(f"{path.relative_to(ROOT)}:{number}")

    assert not offenders, "em dashes found: " + ", ".join(offenders)


def test_the_course_volume_is_declared_and_gitignored():
    """ADR 0010. The app service declared no volumes before Phase 2, so a
    course file would have vanished on the next container recreate."""
    compose = (REPO_ROOT / "docker-compose.yml").read_text()

    assert "course_files:/var/lib/wiser/courses" in compose
    assert "\ncolumes:" not in compose
    assert "course_files:" in compose.split("volumes:")[-1]

    result = subprocess.run(
        ["git", "check-ignore", "-v", "courses/"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, "course files must not be committable"


def test_the_image_owns_the_course_directory():
    """ADR 0010 named this consequence and nothing acted on it.

    Docker initialises a new named volume from whatever the image has at the
    mount point, ownership included. With no directory in the image the volume
    arrives owned by root, the non-root process cannot write to it, and the
    startup check refuses to start the app. Phase 2 could not run under
    Compose at all until the image created the directory as its own user.

    Three places have to agree on the path: the Dockerfile, the Compose mount
    and the setting default. This asserts all three rather than one.
    """
    from wiser.config import Settings

    dockerfile = (ROOT / "Dockerfile").read_text()
    compose = (REPO_ROOT / "docker-compose.yml").read_text()
    configured = str(Settings(_env_file=None).course_files_dir)

    assert "mkdir -p /var/lib/wiser/courses" in dockerfile
    assert "chown -R wiser:wiser /app /var/lib/wiser" in dockerfile
    assert "USER wiser" in dockerfile
    assert dockerfile.index("mkdir -p /var/lib/wiser/courses") < dockerfile.index("USER wiser"), (
        "the directory has to be created while the build still has root"
    )
    assert configured == "/var/lib/wiser/courses"
    assert f"course_files:{configured}" in compose


def test_the_backup_covers_both_artifacts():
    """ADR 0010 retired the claim that a pg_dump restore recovers everything,
    so a backup script that only dumps the database is now a half backup that
    looks complete."""
    backup = (ROOT / "scripts" / "backup.sh").read_text()
    restore = (ROOT / "scripts" / "restore.sh").read_text()

    assert "courses.tar.gz" in backup
    assert "pg_dump" in backup
    assert 'rm -f "$target" "$courses"' in backup, "a half backup must not survive"
    assert "courses.tar.gz" in restore
    assert "refusing to extract over" in restore


def test_the_env_example_documents_every_phase_two_setting():
    """The acceptance criteria assert configured values, so a setting with no
    documented default is a value nobody can find to change."""
    from wiser.config import Settings

    example = (REPO_ROOT / ".env.example").read_text()
    phase_two = {
        "openrouter_api_key",
        "model_default",
        "model_overrides",
        "model_timeout_seconds",
        "model_retry_schedule",
        "model_schema_reask_budget",
        "course_spend_ceiling_usd",
        "daily_spend_alert_usd",
        "exa_api_key",
        "research_searches_per_topic",
        "research_searches_per_course",
        "research_retrievals_per_course",
        "research_judgements_per_course",
        "relevance_accept_margin",
        "relevance_reject_margin",
        "relevance_floor",
        "research_retry_schedule",
        "domain_cap_per_course",
        "extract_max_chars",
        "planner_step_budget_seconds",
        "planner_step_max_attempts",
        "syllabus_revision_cap",
        "draft_expiry_hours",
        "draft_reminder_hours",
        "course_length_warning_days",
        "course_files_dir",
    }
    assert phase_two <= set(Settings.model_fields), "a setting was renamed"

    missing = [name for name in sorted(phase_two) if f"WISER_{name.upper()}=" not in example]
    assert not missing, f".env.example does not document: {missing}"


def test_the_env_example_documents_every_phase_three_setting():
    """ADR 0006 Part 4. Same rule as Phase 2: a value nobody can find is a
    value nobody can change."""
    from wiser.config import Settings

    example = (REPO_ROOT / ".env.example").read_text()
    phase_three = {
        "course_run_ceiling_usd",
        "checkin_fixed_slot",
        "checkin_window_start",
        "checkin_window_end",
        "review_cap_per_session",
        "review_intervals_days",
        "calendar_timeout_seconds",
        "memory_recall_limit",
        "memory_recall_timeout_seconds",
        "quiet_hours_reply_exemption_minutes",
        "end_course_confirm_minutes",
        "session_recap_gap_hours",
        "mem0_api_key",
    }
    assert phase_three <= set(Settings.model_fields), "a setting was renamed"
    missing = [name for name in sorted(phase_three) if f"WISER_{name.upper()}=" not in example]
    assert not missing, f".env.example does not document: {missing}"
    assert "# WISER_CLOCK_OFFSET_HOURS=" in example, "the clock offset must ship commented out"


def test_the_phase_three_vendors_stay_behind_their_ports():
    """SP-M11 and ML-AC-10, asserted by the tool and by reading the source."""
    import inspect

    lint_imports = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run(
        [str(lint_imports)], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert "SP-M11: the processing core never imports the calendar vendor KEPT" in result.stdout
    assert (
        'forbidden_modules = ["wiser.calendar.composio"]' in (ROOT / "pyproject.toml").read_text()
    )
    assert "ML-AC-10: the processing core never imports the memory vendor KEPT" in result.stdout

    from wiser.session import memory, service, slots
    from wiser.worker import handler

    for module in (service, slots, memory, handler):
        source = inspect.getsource(module)
        assert "ComposioCalendarAdapter" not in source
        assert "Mem0Adapter" not in source


def test_the_grading_set_is_shaped_for_the_gate():
    """QE-AC-12. Twenty answers, about 7 correct, 7 partial and 6 wrong,
    across both free-text formats and at least three topics (manual test 17
    step 2). The labels themselves are a person's job to confirm."""
    import json
    from collections import Counter

    data = json.loads((ROOT / "evals" / "grading_set.json").read_text())
    # Phase 5 adds ten spoken items (voice-answers M15), gated separately.
    spoken = [a for a in data["answers"] if a.get("spoken")]
    answers = [a for a in data["answers"] if not a.get("spoken")]
    assert len(spoken) == 10
    assert set(Counter(a["label"] for a in spoken)) == {"correct", "partial", "wrong"}
    assert len(answers) == 20
    assert Counter(a["label"] for a in answers) == {"correct": 7, "partial": 7, "wrong": 6}
    assert len({a["question"] for a in answers}) >= 3
    for answer in answers:
        assert 2 <= len(answer["rubric"]) <= 4
        assert "\u2014" not in json.dumps(answer)


def test_the_new_fault_points_are_documented_and_off_by_default():
    from wiser.config import Settings
    from wiser.faults import FaultPoint, armed

    example = (REPO_ROOT / ".env.example").read_text()

    assert Settings(_env_file=None).fault_injection == ""
    for point in (FaultPoint.CRASH_MID_STEP, FaultPoint.CRASH_AFTER_MARKDOWN):
        assert point.value in example
        assert not armed("", point)


def test_the_env_example_documents_every_phase_four_setting():
    """ADR 0006 Part 5, the same rule as Phases 2 and 3."""
    from wiser.config import Settings

    example = (REPO_ROOT / ".env.example").read_text()
    phase_four = {
        "nudge_first_delay_hours",
        "nudge_policy_id",
        "replan_max_total_shift_days",
        "replan_reminder_hours",
        "replan_merge_window_days",
        "replan_min_runway_days",
        "replan_review_cap",
        "replan_interval_days",
        "verifier_alternatives",
        "verifier_confirm_minutes",
        "verifier_max_searches",
        "verifier_max_fetches",
    }
    assert phase_four <= set(Settings.model_fields), "a setting was renamed"
    missing = [name for name in sorted(phase_four) if f"WISER_{name.upper()}=" not in example]
    assert not missing, f".env.example does not document: {missing}"


def test_the_phase_four_owners_are_fenced():
    """P4-AC-7 and ADR 0017 decision 1, asserted by the tool and by reading
    the source: no owner imports another, none imports the session engine's
    service, and none names a vendor."""
    lint_imports = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run(
        [str(lint_imports)], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert "P4-AC-7: the Phase 4 owners are independent of one another KEPT" in result.stdout
    assert "P4-AC-7: no Phase 4 owner imports the session engine's service KEPT" in result.stdout

    packages = {"nudge": "wiser.nudge", "replan": "wiser.replan", "verifier": "wiser.verifier"}
    for name in packages:
        for path in sorted((ROOT / "src" / "wiser" / name).rglob("*.py")):
            source = path.read_text()
            others = [p for n, p in packages.items() if n != name]
            assert not any(f"from {o}" in source or f"import {o}" in source for o in others), path
            assert "wiser.session.service" not in source, path
            for vendor in (
                "OpenRouterClient",
                "ExaAdapter",
                "ComposioCalendarAdapter",
                "Mem0Adapter",
                "TelegramAdapter",
            ):
                assert vendor not in source, (path, vendor)


def test_the_phase_four_eval_sets_are_shaped_for_their_gates():
    """MV-AC-13, WR-AC-10 and MV-AC-14. The sets the release gates read."""
    import json

    evals = ROOT / "evals"
    sources = json.loads((evals / "source_set.json").read_text())
    assert len(sources["sources"]) == 10 and sources["gate"] == 8
    assert {s["label"] for s in sources["sources"]} == {"worth_reading", "mixed", "skip"}
    for source in sources["sources"]:
        assert source["extract"].strip() and source["topic"] and source["concept"]
    approvals = json.loads((evals / "approval_set.json").read_text())
    labels = [r["label"] for r in approvals["replies"]]
    assert len(labels) >= 25 and set(labels) == {"approve", "decline", "unrelated"}
    intents = json.loads((evals / "verify_intent_set.json").read_text())
    size = len(intents["read_list"])
    for message in intents["messages"]:
        assert message["item"] is None or 1 <= message["item"] <= size
    for data in (sources, approvals, intents):
        assert isinstance(data["confirmed"], bool)


def test_the_env_example_documents_every_phase_five_setting():
    """ADR 0006 Part 6 and P5-AC-3, the same rule as Phases 2 to 4."""
    from wiser.config import Settings

    example = (REPO_ROOT / ".env.example").read_text()
    phase_five = {
        "verifier_fallback_searches",
        "elevenlabs_api_key",
        "elevenlabs_base_url",
        "voice_model",
        "voice_language",
        "voice_confidence_threshold",
        "voice_max_duration_seconds",
        "voice_echo_chars",
        "elevenlabs_timeout_seconds",
        "voice_cost_usd_per_hour",
        "voice_run_budget_seconds",
        "voice_max_attempts",
        "supabase_url",
        "dashboard_email",
        "jwks_cache_seconds",
        "link_code_minutes",
        "link_code_max_attempts",
        "link_code_lockout_minutes",
        "composio_api_key",
        "composio_base_url",
        "composio_auth_config_id",
        "composio_user_id",
        "octen_api_key",
        "octen_base_url",
        "octen_timeout_seconds",
    }
    assert phase_five <= set(Settings.model_fields), "a setting was renamed"
    missing = [name for name in sorted(phase_five) if f"WISER_{name.upper()}=" not in example]
    assert not missing, f".env.example does not document: {missing}"


def test_the_phase_five_scrub_list_covers_speech_and_credentials():
    """VA-AC-15 and P5-AC-4: nothing spoken, and no credential the dashboard
    handles, can leave the process as a telemetry property."""
    from wiser.telemetry.base import FORBIDDEN_PROPERTIES

    assert {"transcript", "audio", "file_id", "token", "code", "link_code"} <= FORBIDDEN_PROPERTIES


def test_the_speech_vendor_stays_behind_its_port():
    """P5-AC-3 and ADR 0021 decision 2, by the tool and by reading the source."""
    lint_imports = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run(
        [str(lint_imports)], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert "P5-AC-3: the processing core never imports the speech vendor KEPT" in result.stdout
    for path in (
        ROOT / "src" / "wiser" / "speech" / "stage.py",
        ROOT / "src" / "wiser" / "worker" / "handler.py",
        ROOT / "src" / "wiser" / "session" / "service.py",
    ):
        assert "ElevenLabsSpeechToText" not in path.read_text(), path


def test_the_adr_0015_token_path_is_gone():
    """ADR 0023 decision 6. No Google client, token cipher or CLI connect
    command remains, and no setting or column holds a Google token."""
    from wiser.config import Settings

    for name in ("google_client_id", "google_client_secret", "token_encryption_key"):
        assert name not in Settings.model_fields, name
    for path in ("calendar/google.py", "calendar/tokens.py"):
        assert not (ROOT / "src" / "wiser" / path).exists(), path
    example = (REPO_ROOT / ".env.example").read_text()
    assert "WISER_GOOGLE_CLIENT_SECRET=" not in example
    assert "WISER_TOKEN_ENCRYPTION_KEY=" not in example


def test_the_dashboard_is_same_origin_with_no_cors():
    """DA-AC-18 and ADR 0022 decision 11: Caddy serves the static export and
    proxies the API, the health view and the webhook; nothing adds CORS."""
    caddyfile = (REPO_ROOT / "infra" / "Caddyfile").read_text()
    assert "@backend path /api/* /health {$WISER_WEBHOOK_PATH:/telegram/webhook}" in caddyfile
    assert "root * /srv/dashboard" in caddyfile
    assert "try_files {path} {path}/index.html /index.html" in caddyfile
    assert "Access-Control" not in caddyfile
    dockerfile = (REPO_ROOT / "infra" / "caddy" / "Dockerfile").read_text()
    assert "COPY --from=dashboard /dashboard/out /srv/dashboard" in dockerfile
    for path in (ROOT / "src" / "wiser" / "api").rglob("*.py"):
        assert "CORSMiddleware" not in path.read_text(), path
    config = (REPO_ROOT / "dashboard" / "next.config.mjs").read_text()
    assert 'output: "export"' in config


def test_the_fallback_search_vendor_stays_behind_its_port():
    """P5-AC-3 and ADR 0024 decision 1."""
    lint_imports = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run(
        [str(lint_imports)], cwd=ROOT, capture_output=True, text=True, check=False
    )
    line = "P5-AC-3: the processing core never imports the fallback search vendor KEPT"
    assert line in result.stdout
    for path in (
        ROOT / "src" / "wiser" / "research" / "service.py",
        ROOT / "src" / "wiser" / "planner" / "service.py",
        ROOT / "src" / "wiser" / "verifier" / "service.py",
    ):
        assert "OctenAdapter" not in path.read_text(), path


def test_only_the_settings_record_writes_the_live_settings():
    """DA-AC-12, as ADR 0022 decision 2 built it: the holder writes the
    settings record's values into the one shared Settings object, so every
    reader sees them. No other module assigns those fields or reads them
    from the process environment."""
    import re

    fields = (
        "timezone",
        "quiet_hours_start",
        "quiet_hours_end",
        "checkin_window_start",
        "checkin_window_end",
        "checkin_fixed_slot",
    )
    assignment = re.compile(r"\bsettings\.(" + "|".join(fields) + r")\s*=[^=]")
    environ = re.compile(r"os\.environ.*WISER_(TIMEZONE|QUIET_HOURS_(START|END)|CHECKIN_)")
    for path in (ROOT / "src" / "wiser").rglob("*.py"):
        if path.name in {"settings_record.py", "config.py"}:
            continue
        source = path.read_text()
        assert not assignment.search(source), f"{path} assigns a live setting"
        assert not environ.search(source), f"{path} reads a schedule setting from the environment"
    record = (ROOT / "src" / "wiser" / "settings_record.py").read_text()
    assert "setattr(self._settings, name" in record


def test_the_secret_scan_catches_every_phase_five_key():
    """P5-AC-3. The ElevenLabs, Composio and Octen keys are caught, quoted in
    code and unquoted in a .env line. The samples are invented, and each
    source line carries the scanner's exemption marker so this file stays
    clean."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from secret_scan import scan_line

    planted = [
        "WISER_ELEVENLABS_API_KEY=sk_3f9a1c7e5b2d8f4a6c0e9b1d7f3a5c8e2b4d6f8a",  # secret-scan:allow
        "WISER_COMPOSIO_API_KEY=ak_7fQ2mXv9LpR4sT8wZ1yB",  # secret-scan:allow
        "WISER_OCTEN_API_KEY=oc4Hd8Kq2Wm7Zp1Xv5Rt9Ln3",  # secret-scan:allow
        'composio_api_key = "ak_7fQ2mXv9LpR4sT8wZ1yB"',  # secret-scan:allow
        'octen_api_key = "oc4Hd8Kq2Wm7Zp1Xv5Rt9Ln3"',  # secret-scan:allow
    ]
    for sample in planted:
        assert scan_line(sample), f"the scanner missed {sample[:32]!r}"
    benign = [
        "WISER_COMPOSIO_API_KEY=",
        "WISER_OCTEN_API_KEY=${WISER_OCTEN_API_KEY_FROM_THE_HOST}",
        "WISER_ELEVENLABS_API_KEY=your-elevenlabs-key",
        "WISER_SUPABASE_ANON_KEY=",
    ]
    for sample in benign:
        assert not scan_line(sample), f"the scanner cried wolf over {sample[:32]!r}"


def test_the_transcribe_task_slot_is_registered():
    """P5-AC-3 and ADR 0021 decision 6. The voice ledger row's slot exists
    and the stage writes its spend under it (the integration case
    TestCase13Spend reads the rows by this slot)."""
    from wiser.models import TaskSlot

    assert TaskSlot.TRANSCRIBE.value == "transcribe"
    stage = (ROOT / "src" / "wiser" / "speech" / "stage.py").read_text()
    assert "TaskSlot.TRANSCRIBE" in stage


PHASE_FIVE_PLANS = (
    "voice-answers",
    "dashboard",
    "search-fallback",
    "slot-picker",
)


def _taxonomy_names(feature: str) -> set[str]:
    import re

    text = (REPO_ROOT / "docs" / "metrics" / f"{feature}_tracking_plan.md").read_text()
    section = text.split("## 5. Event Taxonomy", 1)[1].split("\n## ", 1)[0]
    names: set[str] = set()
    for line in section.splitlines():
        if line.startswith("| `"):
            first_cell = line.split("|")[1]
            names |= set(re.findall(r"`([a-z_]+)`", first_cell))
    return names


def test_the_phase_five_taxonomy_matches_the_tracking_plans():
    """P5-AC-4. Every Phase 5 event in the code is in a Phase 5 tracking
    plan's taxonomy, and every event those plans name exists in the code."""
    from wiser.telemetry.base import Event

    members = list(Event)
    phase_five = {str(e) for e in members[members.index(Event.VOICE_RECEIVED) :]}
    documented = set().union(*(_taxonomy_names(f) for f in PHASE_FIVE_PLANS))
    missing = sorted(phase_five - documented)
    assert not missing, f"Phase 5 events missing from the tracking plans: {missing}"
    known = {str(e) for e in members}
    for feature in ("voice-answers", "dashboard", "search-fallback"):
        unknown = sorted(_taxonomy_names(feature) - known)
        assert not unknown, f"{feature} tracking plan names unknown events: {unknown}"
