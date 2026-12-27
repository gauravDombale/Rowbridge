"""A stand-in for HubSpot that behaves as its documentation says. Nothing reaches the network."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import respx

from rowbridge.connectors.hubspot import API

STAGE_ORDER = ["lead", "salesqualifiedlead", "customer", "other"]


class FakeHubSpot:
    def __init__(self, *first_answers: httpx.Response | Exception, key: str = "test-key") -> None:
        self.first_answers = list(first_answers)
        """Given before the normal behaviour starts, one for each call."""
        self.key = key
        self.contacts: dict[str, dict[str, str]] = {}
        self.properties = {"email", "firstname"}
        self.requests: list[tuple[str, str, Any]] = []
        self.refuse: Callable[[dict[str, Any]], str | None] = lambda _: None
        """A reason to answer 207 with an error for one contact."""
        self.reject: Callable[[dict[str, Any]], str | None] = lambda _: None
        """A reason to refuse the whole batch with a 400."""

    @property
    def client(self) -> httpx.AsyncClient:
        # Any call to another address fails, so nothing can slip out
        router = respx.MockRouter(base_url=API)
        router.route().mock(side_effect=self.answer)
        return httpx.AsyncClient(
            base_url=API,
            transport=httpx.MockTransport(router.async_handler),
            headers={"Authorization": f"Bearer {self.key}"},
        )

    def answer(self, request: httpx.Request) -> httpx.Response:
        body: Any = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        if self.first_answers:
            first = self.first_answers.pop(0)
            if isinstance(first, Exception):
                raise first
            return first
        if request.headers["Authorization"] != "Bearer test-key":
            return httpx.Response(401, json={"message": "Authentication credentials not found"})
        path = request.url.path
        if path.endswith("/batch/upsert"):
            return self.upsert(body["inputs"])
        if path.endswith("/search"):
            return self.search(body)
        if path.endswith("/batch/archive"):
            assert len(body["inputs"]) <= 100
            for item in body["inputs"]:
                del self.contacts[item["id"].removeprefix("id-")]
            return httpx.Response(204)
        if path.startswith("/crm/properties/"):
            if request.method == "GET":
                return httpx.Response(200, json={"results": [{"name": n} for n in self.properties]})
            self.properties.add(body["name"])
            return httpx.Response(201, json=body)
        return httpx.Response(404, json={"message": "no such path"})

    def upsert(self, inputs: list[dict[str, Any]]) -> httpx.Response:
        assert len(inputs) <= 100
        if reason := next((r for item in inputs if (r := self.reject(item))), None):
            return httpx.Response(400, json={"category": "VALIDATION_ERROR", "message": reason})
        results, errors = [], []
        for item in inputs:
            assert item["idProperty"] == "email"
            if reason := self.refuse(item):
                context = {"objectWriteTraceId": [item["objectWriteTraceId"]]}
                errors.append({"status": "error", "message": reason, "context": context})
                continue
            known = self.contacts.get(item["id"])
            properties = dict(item["properties"])
            if known and (old := known.get("lifecyclestage")):
                new = properties.get("lifecyclestage", old)
                properties["lifecyclestage"] = max(old, new, key=STAGE_ORDER.index)
            self.contacts[item["id"]] = {**(known or {}), **properties}
            results.append(
                {
                    "id": f"id-{item['id']}",
                    "new": known is None,
                    "properties": self.contacts[item["id"]],
                }
            )
        body = {"status": "COMPLETE", "results": results}
        if errors:
            return httpx.Response(207, json={**body, "errors": errors, "numErrors": len(errors)})
        return httpx.Response(200, json=body)

    def search(self, body: dict[str, Any]) -> httpx.Response:
        (group,) = body["filterGroups"]
        assert group["filters"] == [{"propertyName": "rb_import_id", "operator": "HAS_PROPERTY"}]
        start = int(body.get("after", 0))
        # The search can lag, so contacts without an import id are among the answers
        found = [{"id": f"id-{e}", "properties": p} for e, p in sorted(self.contacts.items())]
        page: dict[str, Any] = {"results": found[start : start + body["limit"]]}
        if start + body["limit"] < len(found):
            page["paging"] = {"next": {"after": str(start + body["limit"])}}
        return httpx.Response(200, json=page)
