"""Loads contacts into HubSpot, 100 at a time, and reports on every row.

Written after HubSpot's own pages for API version 2026-09. Contacts are matched by email, and
HubSpot then wants every property sent each time.
"""

import random
import uuid
from collections.abc import Collection, Sequence
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception_type,
    stop_after_attempt,
)

from rowbridge.connectors.base import ContactRow, LoadResult, Outcome, RowResult
from rowbridge.settings import Settings
from rowbridge.telemetry import log

API = "https://api.hubapi.com"
BATCH_SIZE = 100
TRIES = 5
TIMEOUT_SECONDS = 30
MAX_WAIT_SECONDS = 60
MAX_MESSAGE_CHARS = 300

PROPERTIES = {
    "email": "email",
    "first_name": "firstname",
    "last_name": "lastname",
    "phone": "phone",
    "company": "company",
    "job_title": "jobtitle",
    "lifecycle_stage": "lifecyclestage",
    "country": "country",
    "signup_date": "rb_signup_date",
    "contract_value": "rb_contract_value",
}
IMPORT_ID = "rb_import_id"
STAGES = {
    "lead": "lead",
    "qualified": "salesqualifiedlead",
    "customer": "customer",
    "churned": "other",
}


class HubSpotError(Exception):
    """HubSpot refused a call or could not be reached. `code` is one of our own words."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


def make_client(settings: Settings) -> httpx.AsyncClient:
    key = settings.hubspot_service_key.get_secret_value().strip()
    if not key:
        raise ValueError("HUBSPOT_SERVICE_KEY is needed to reach HubSpot")
    return httpx.AsyncClient(
        base_url=API, timeout=TIMEOUT_SECONDS, headers={"Authorization": f"Bearer {key}"}
    )


class _Busy(Exception):
    """HubSpot is busy, down or out of reach, so the same call may work a little later."""

    def __init__(self, response: httpx.Response | None) -> None:
        super().__init__("busy")
        self.status = response.status_code if response else None
        self.retry_after = response.headers.get("Retry-After", "") if response else ""


def _wait_seconds(state: RetryCallState) -> float:
    problem = state.outcome.exception() if state.outcome else None
    if isinstance(problem, _Busy) and problem.retry_after.isdigit():
        return min(int(problem.retry_after), MAX_WAIT_SECONDS)
    # Between half and all of 2, 4, 8 and 16 seconds, so several workers do not come back together
    return 2.0**state.attempt_number * random.uniform(0.5, 1)


def _log_wait(state: RetryCallState) -> None:
    problem = state.outcome.exception() if state.outcome else None
    log.warning("hubspot_busy", status=getattr(problem, "status", None))


async def request(
    client: httpx.AsyncClient, method: str, path: str, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One call, with waits and new tries when HubSpot is busy or down."""
    tries = AsyncRetrying(
        stop=stop_after_attempt(TRIES),
        wait=_wait_seconds,
        retry=retry_if_exception_type(_Busy),
        before_sleep=_log_wait,
        reraise=True,
    )
    try:
        return await tries(_request_once, client, method, path, body)
    except _Busy as problem:
        raise HubSpotError("unavailable", "HubSpot did not answer after five tries.") from problem


async def _request_once(
    client: httpx.AsyncClient, method: str, path: str, body: dict[str, Any] | None
) -> dict[str, Any]:
    try:
        response = await client.request(method, path, json=body)
    except httpx.TransportError as problem:
        raise _Busy(None) from problem
    # 423 is HubSpot's short lock after many writes
    if response.status_code in {423, 429} or response.is_server_error:
        raise _Busy(response)
    if not response.is_success:
        raise _refusal(response)
    answer: dict[str, Any] = response.json() if response.content else {}
    return answer


def _refusal(response: httpx.Response) -> HubSpotError:
    if response.status_code in {401, 403}:
        return HubSpotError("key_refused", "HubSpot refused the service key or its scopes.")
    code = "not_accepted" if response.status_code == 400 else f"http_{response.status_code}"
    try:
        body = response.json()
    except ValueError:
        body = {}
    message = body.get("message") if isinstance(body, dict) else None
    return HubSpotError(code, _short(message))


def _short(message: Any) -> str:
    text = message if isinstance(message, str) and message else "HubSpot gave no reason."
    return text[:MAX_MESSAGE_CHARS]


class HubSpotConnector:
    def __init__(
        self,
        client: httpx.AsyncClient,
        api_version: str,
        import_id: uuid.UUID,
        mapped: Collection[str],
    ) -> None:
        self.client = client
        self.path = f"/crm/objects/{api_version}/contacts/batch/upsert"
        self.import_id = import_id
        self.mapped = set(mapped)
        """Fields that this file has a column for. Others are not touched in HubSpot."""

    async def load(self, rows: Sequence[ContactRow]) -> LoadResult:
        result = LoadResult()
        for start in range(0, len(rows), BATCH_SIZE):
            try:
                result.rows += await self._load_batch(rows[start : start + BATCH_SIZE])
            except HubSpotError as problem:
                # The next batches would meet the same answer
                result.rows += [
                    RowResult(row.row_id, "failed", problem.code, problem.message)
                    for row in rows[start:]
                ]
                break
        return result

    async def _load_batch(self, rows: Sequence[ContactRow]) -> list[RowResult]:
        body = {"inputs": [self._input(row) for row in rows]}
        try:
            answer = await request(self.client, "POST", self.path, body)
        except HubSpotError as problem:
            if problem.code != "not_accepted":
                raise
            if len(rows) == 1:
                return [RowResult(rows[0].row_id, "failed", problem.code, problem.message)]
            # One bad contact can get a whole batch refused, so halves find it
            middle = len(rows) // 2
            return await self._load_batch(rows[:middle]) + await self._load_batch(rows[middle:])
        return self._read(rows, answer)

    def _input(self, row: ContactRow) -> dict[str, Any]:
        email = row.values["email"] or ""
        properties = {"email": email, IMPORT_ID: str(self.import_id)}
        for field, name in PROPERTIES.items():
            value = row.values[field]
            if field not in self.mapped or field == "email":
                continue
            if field == "lifecycle_stage":
                # An empty stage would erase the one HubSpot has, so it is left out
                if value:
                    properties[name] = STAGES[value]
                continue
            properties[name] = value or ""
        return {
            "id": email,
            "idProperty": "email",
            "objectWriteTraceId": str(row.row_id),
            "properties": properties,
        }

    def _read(self, rows: Sequence[ContactRow], answer: dict[str, Any]) -> list[RowResult]:
        """Finds each row's part of the answer by its trace id, or else by its email."""
        done: dict[str, dict[str, Any]] = {}
        for item in answer.get("results", []):
            email = item.get("properties", {}).get("email") or ""
            for key in (item.get("objectWriteTraceId"), email.lower()):
                if key:
                    done[key] = item
        refused: dict[str, str] = {}
        for error in answer.get("errors", []):
            for keys in error.get("context", {}).values():
                refused.update((str(key).lower(), _short(error.get("message"))) for key in keys)
        return [self._row_result(row, done, refused) for row in rows]

    def _row_result(
        self, row: ContactRow, done: dict[str, dict[str, Any]], refused: dict[str, str]
    ) -> RowResult:
        keys = (str(row.row_id), row.values["email"] or "")
        if item := next((done[key] for key in keys if key in done), None):
            outcome: Outcome = "created" if item.get("new") else "updated"
            sent = STAGES.get(row.values["lifecycle_stage"] or "")
            kept = item.get("properties", {}).get("lifecyclestage")
            if "lifecycle_stage" in self.mapped and sent and kept and kept != sent:
                warning = f'HubSpot kept the stage "{kept}", because stages only move forward.'
                return RowResult(row.row_id, outcome, "stage_kept", warning)
            return RowResult(row.row_id, outcome)
        message = next((refused[key] for key in keys if key in refused), None)
        return RowResult(
            row.row_id, "failed", "not_accepted", message or "HubSpot did not say what happened."
        )
