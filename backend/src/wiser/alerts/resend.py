"""Email alerts through Resend (ADR 0006).

POST https://api.resend.com/emails with a bearer token. Sending from the
Resend onboarding domain works before a custom domain is verified, which is
why ADR 0006 chose it: M14 is not blocked waiting on DNS.

This class never raises. An unreachable provider returns a failed
AlertResult, which the caller surfaces on the health endpoint.
"""

from __future__ import annotations

import httpx

from wiser.alerts.base import AlertResult, AlertType
from wiser.logging import get_logger

log = get_logger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"


class ResendAlertSender:
    channel = "email"

    def __init__(
        self,
        api_key: str,
        *,
        from_email: str,
        to_email: str,
        endpoint: str = RESEND_ENDPOINT,
        client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._api_key = api_key
        self._from = from_email
        self._to = to_email
        self._endpoint = endpoint
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def send(self, alert_type: AlertType, subject: str, body: str) -> AlertResult:
        payload = {
            "from": self._from,
            "to": [self._to],
            "subject": subject,
            "text": body,
        }
        try:
            response = await self._client.post(
                self._endpoint,
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except Exception as exc:  # noqa: BLE001  alerting is best effort
            log.warning(
                "alert email failed to send",
                extra={"alert_type": str(alert_type), "error_class": type(exc).__name__},
            )
            return AlertResult(delivered=False, error=type(exc).__name__)

        if response.status_code >= 400:
            log.warning(
                "alert email rejected",
                extra={"alert_type": str(alert_type), "status": response.status_code},
            )
            return AlertResult(delivered=False, error=f"HTTP {response.status_code}")
        return AlertResult(delivered=True)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
