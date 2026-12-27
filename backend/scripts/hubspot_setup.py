"""Creates Rowbridge's three contact properties in HubSpot when they are missing. Asks first.

Run it once for a HubSpot test account: make hubspot-setup
"""

import asyncio
import sys
from typing import Any

import httpx

from rowbridge.connectors.hubspot import HubSpotError, make_client, request
from rowbridge.settings import get_settings

GROUP = "contactinformation"
WANTED = [
    {"name": "rb_signup_date", "label": "Rowbridge signup date", "type": "date"},
    {"name": "rb_contract_value", "label": "Rowbridge contract value", "type": "number"},
    {"name": "rb_import_id", "label": "Rowbridge import", "type": "string"},
]
FIELD_TYPES = {"date": "date", "number": "number", "string": "text"}


async def missing(client: httpx.AsyncClient, path: str) -> list[dict[str, Any]]:
    answer = await request(client, "GET", path)
    there = {item["name"] for item in answer["results"]}
    return [wanted for wanted in WANTED if wanted["name"] not in there]


async def set_up(client: httpx.AsyncClient, api_version: str) -> None:
    path = f"/crm/properties/{api_version}/contacts"
    todo = await missing(client, path)
    if not todo:
        print("All three properties are there already.")
        return
    print(f"This adds to your HubSpot account: {', '.join(item['name'] for item in todo)}")
    if await asyncio.to_thread(input, "Type yes to go on: ") != "yes":
        sys.exit("Nothing was changed.")
    for item in todo:
        body = {**item, "fieldType": FIELD_TYPES[item["type"]], "groupName": GROUP}
        await request(client, "POST", path, body)
        print(f"Added {item['name']}")


async def main() -> None:
    settings = get_settings()
    if not settings.hubspot_service_key.get_secret_value():
        sys.exit("Put your HUBSPOT_SERVICE_KEY in .env first.")
    async with make_client(settings) as client:
        try:
            await set_up(client, settings.hubspot_api_version)
        except HubSpotError as problem:
            sys.exit(problem.message)


if __name__ == "__main__":
    asyncio.run(main())
