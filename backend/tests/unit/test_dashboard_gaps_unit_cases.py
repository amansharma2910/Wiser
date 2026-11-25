"""Dashboard M17 and DA-AC-12: unit and static cases.

The local development fakes are refused in production and accept only the
one development token; every entrypoint records at startup whether the live
settings holder is shared in one process (ADR 0022 decision 2).
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from wiser.api.auth import DEV_TOKEN, AuthError, DevTokenVerifier
from wiser.config import Settings
from wiser.factories import build_calendar_adapter
from wiser.settings_record import record_single_process

SRC = Path(__file__).resolve().parents[2] / "src" / "wiser"


def base(**kw) -> Settings:
    return Settings(_env_file=None, timezone="UTC", **kw)


class TestM17DevelopmentFakes:
    def test_the_fakes_are_refused_in_production(self):
        with pytest.raises(ValidationError, match="WISER_DASHBOARD_FAKES"):
            base(environment="production", dashboard_fakes=True)

    def test_they_are_off_by_default(self):
        assert base().dashboard_fakes is False
        assert build_calendar_adapter(base()) is None

    async def test_the_dev_verifier_accepts_only_the_dev_token(self):
        verifier = DevTokenVerifier(email="dev@example.com")
        who = await verifier.verify(DEV_TOKEN)
        assert who.email == "dev@example.com"
        with pytest.raises(AuthError) as refused:
            await verifier.verify("anything-else")
        assert refused.value.status == 401

    async def test_the_fake_calendar_connects_at_once_and_a_real_key_wins(self):
        fake = build_calendar_adapter(base(dashboard_fakes=True))
        account, url = await fake.link(user_id="u")
        assert await fake.status(account) == "ACTIVE"
        assert url.startswith("https://")
        real = build_calendar_adapter(base(dashboard_fakes=True, composio_api_key="k"))
        assert type(real).__name__ == "ComposioCalendarAdapter"
        await real.close()


class TestDaAc12SingleProcessGuard:
    def test_the_single_process_entrypoint_records_that_the_holder_is_shared(self, caplog):
        with caplog.at_level(logging.INFO):
            record_single_process("run")
        [record] = [r for r in caplog.records if "settings holder" in r.getMessage()]
        assert record.levelno == logging.INFO
        assert "one process" in record.getMessage()

    def test_the_api_alone_warns_that_it_holds_its_own(self, caplog):
        with caplog.at_level(logging.INFO):
            record_single_process("api")
        [record] = [r for r in caplog.records if "settings holder" in r.getMessage()]
        assert record.levelno == logging.WARNING
        assert "wiser.run" in record.getMessage()

    @pytest.mark.parametrize(
        ("path", "entrypoint"), [("run.py", "run"), ("api/__main__.py", "api")]
    )
    def test_every_entrypoint_records_it_at_startup(self, path, entrypoint):
        source = (SRC / path).read_text(encoding="utf-8")
        assert f'record_single_process("{entrypoint}")' in source
