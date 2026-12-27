"""Archives the contacts that Rowbridge loaded into HubSpot, and no others. Asks first.

HubSpot keeps archived contacts in its recycling bin for 90 days. Run it: make hubspot-reset
"""

import asyncio
import sys
from typing import Any

import httpx

from rowbridge.connectors.hubspot import BATCH_SIZE, IMPORT_ID, HubSpotError, make_client, request
from rowbridge.settings import get_settings

PAGE = 200
# HubSpot's search gives no more than this for one query
MOST = 10_000


async def loaded_contacts(client: httpx.AsyncClient, api_version: str) -> list[str]:
    """The ids of contacts whose import id is set. Checked again here, whatever the search says."""
    found: list[str] = []
    after: str | None = None
    while len(found) < MOST:
        body: dict[str, Any] = {
            "filterGroups": [
                {"filters": [{"propertyName": IMPORT_ID, "operator": "HAS_PROPERTY"}]}
            ],
            "properties": [IMPORT_ID],
            "limit": PAGE,
        }
        if after:
            body["after"] = after
        answer = await request(client, "POST", f"/crm/objects/{api_version}/contacts/search", body)
        found += [item["id"] for item in answer["results"] if item["properties"].get(IMPORT_ID)]
        after = answer.get("paging", {}).get("next", {}).get("after")
        if not after:
            break
    return found


async def reset(client: httpx.AsyncClient, api_version: str) -> None:
    ids = await loaded_contacts(client, api_version)
    if not ids:
        print("Rowbridge has no contacts in this HubSpot account.")
        return
    print(f"This archives {len(ids)} contacts that Rowbridge loaded. Others are not touched.")
    if await asyncio.to_thread(input, "Type yes to go on: ") != "yes":
        sys.exit("Nothing was changed.")
    path = f"/crm/objects/{api_version}/contacts/batch/archive"
    for start in range(0, len(ids), BATCH_SIZE):
        batch = ids[start : start + BATCH_SIZE]
        await request(client, "POST", path, {"inputs": [{"id": found} for found in batch]})
    print(f"Archived {len(ids)} contacts.")
    if len(ids) >= MOST:
        print("There may be more. Run it again in a minute.")


async def main() -> None:
    settings = get_settings()
    if not settings.hubspot_service_key.get_secret_value():
        sys.exit("Put your HUBSPOT_SERVICE_KEY in .env first.")
    async with make_client(settings) as client:
        try:
            await reset(client, settings.hubspot_api_version)
        except HubSpotError as problem:
            sys.exit(problem.message)


if __name__ == "__main__":
    asyncio.run(main())
