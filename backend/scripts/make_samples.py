"""Makes the three demo files and their saved mappings in `samples/`. Same result every time.

`messy_crm.csv` is built so that exactly one question comes up: the order of its dates.
"""

import csv
import io
import json
import random
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from evals.generate import workbook_bytes
from faker import Faker

from rowbridge.core.recipe import (
    Copy,
    FieldMapping,
    MapValues,
    Op,
    ParseDate,
    ParseNumber,
    ParsePhone,
    SplitName,
    Unmapped,
    ValuePair,
    make_recipe,
)
from rowbridge.core.schema import CONTACT
from rowbridge.readers import Limits, read_table
from rowbridge.settings import SAMPLES

LIMITS = Limits(max_bytes=2 * 1024 * 1024, max_rows=5000, max_columns=60)
CRM_HEADERS = [
    "Contact Name", "E-mail", "Phone #", "Company", "Role", "Status", "Country", "Added",
    "Deal Size", "Owner",
]  # fmt: skip
STAGES = {
    "New": "lead", "Prospect": "lead", "Demo done": "qualified", "SQL": "qualified",
    "Won": "customer", "Active client": "customer", "Lost": "churned", "Cancelled": "churned",
}  # fmt: skip
COUNTRIES = {"USA": "US", "United States": "US", "UK": "GB", "United Kingdom": "GB"}
ROLES = ["Head of Sales", "Operations Manager", "CTO", "Buyer", "Finance Lead", "Founder"]


def people(seed: int, count: int) -> list[tuple[str, str, str, str]]:
    """First name, last name, email and company. All invented."""
    fake = Faker("en_US")
    fake.seed_instance(seed)
    found: dict[str, tuple[str, str, str, str]] = {}
    while len(found) < count:
        first, last = fake.first_name(), fake.last_name()
        email = f"{first}.{last}@example.com".lower()
        found[email] = (first, last, email, fake.company())
    return list(found.values())


def crm_rows(seed: int, count: int, first_day: date) -> list[list[str]]:
    rng = random.Random(seed)
    rows = []
    for first, last, email, company in people(seed, count):
        country = rng.choice(list(COUNTRIES))
        if COUNTRIES[country] == "US":
            phone = f"+1 202-555-{rng.randrange(100, 200):04}"
        else:
            phone = f"+44 20 7946 {rng.randrange(1000):04}"
        # No day is over 12, so 03/04/2025 could be either
        added = first_day + timedelta(days=rng.randrange(300))
        added = added.replace(day=(added.day - 1) % 12 + 1)
        style = rng.choice(["%m/%d/%Y", "%m/%d/%Y", "%Y-%m-%d", "%b %d, %Y"])
        rows.append(
            [
                f"{first} {last}", email, phone, company, rng.choice(ROLES),
                rng.choice(list(STAGES)), country, added.strftime(style),
                f"${rng.randrange(500, 90_000):,}.00", rng.choice(["Kim", "Sam"]),
            ]
        )  # fmt: skip
    return rows


def messy_crm() -> bytes:
    rng = random.Random(7)
    rows = crm_rows(7, 60, date(2025, 1, 1))
    for _ in range(4):
        repeat = list(rng.choice(rows))
        repeat[1] = repeat[1].upper()
        repeat[4] = rng.choice(ROLES)
        rows.append(repeat)
    rows[11][1] = rows[11][1].replace("@", " at ")
    rows[23][2] = "n/a"
    rows[31][8] = "-"
    rng.shuffle(rows)
    return csv_bytes([CRM_HEADERS, *rows])


def next_month() -> bytes:
    return csv_bytes([CRM_HEADERS, *crm_rows(8, 25, date(2026, 1, 1))])


def events_export() -> bytes:
    rng = random.Random(9)
    headers = ["Attendee", "Mail", "Mobile", "Organisation", "Job", "Registered", "Contract (EUR)"]
    rows: list[list[Any]] = [
        ["Partner Day 2026, registrations"], ["Exported by the events team"], headers
    ]  # fmt: skip
    for first, last, email, company in people(9, 40):
        amount = f"{rng.randrange(500, 90_000):,}.{rng.choice(['00', '50'])}"
        rows.append(
            [
                f"{last}, {first}", email, f"020 7946 {rng.randrange(1000):04}", company,
                rng.choice(ROLES), date(2026, 3, 1) + timedelta(days=rng.randrange(90)),
                amount.translate(str.maketrans(",.", ".,")) + " €",
            ]
        )  # fmt: skip
    return workbook_bytes(rows)


def csv_bytes(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return buffer.getvalue().encode()


def recipe(ops: dict[str, tuple[Op, str, str]]) -> list[FieldMapping]:
    nothing: tuple[Op, str, str] = (Unmapped(), "high", "No column holds this.")
    fields = []
    for name in CONTACT.names:
        op, confidence, evidence = ops.get(name, nothing)
        fields.append(
            FieldMapping.model_validate(
                {"target": name, "op": op, "confidence": confidence, "evidence": evidence,
                 "alternatives": []}
            )
        )  # fmt: skip
    return fields


def pairs(values: dict[str, str]) -> list[ValuePair]:
    return [ValuePair(from_=text, to=meaning) for text, meaning in values.items()]


CRM_RECIPE = recipe(
    {
        "email": (Copy(source="E-mail"), "high", '"E-mail" holds email addresses.'),
        "first_name": (
            SplitName(source="Contact Name", part="first"),
            "high",
            '"Contact Name" holds first and last names together.',
        ),
        "last_name": (
            SplitName(source="Contact Name", part="last"),
            "high",
            '"Contact Name" holds first and last names together.',
        ),
        "phone": (
            ParsePhone(source="Phone #", default_region=None, region_source="country"),
            "high",
            '"Phone #" holds numbers with country codes.',
        ),
        "company": (Copy(source="Company"), "high", '"Company" holds company names.'),
        "job_title": (Copy(source="Role"), "high", '"Role" holds job titles such as "CTO".'),
        "lifecycle_stage": (
            MapValues(source="Status", pairs=pairs(STAGES)),
            "high",
            '"Status" holds sales stages such as "Won" and "Prospect".',
        ),
        "country": (
            MapValues(source="Country", pairs=pairs(COUNTRIES)),
            "high",
            '"Country" holds country names.',
        ),
        "signup_date": (
            ParseDate(source="Added", formats=["%m/%d/%Y", "%Y-%m-%d", "%b %d, %Y"]),
            "low",
            '"Added" holds dates, but none shows whether the day or the month comes first.',
        ),
        "contract_value": (
            ParseNumber(source="Deal Size", decimal=".", thousands=","),
            "high",
            '"Deal Size" holds dollar amounts.',
        ),
    }
)
EVENTS_RECIPE = recipe(
    {
        "email": (Copy(source="Mail"), "high", '"Mail" holds email addresses.'),
        "first_name": (
            SplitName(source="Attendee", part="first"),
            "high",
            '"Attendee" holds names written "Last, First".',
        ),
        "last_name": (
            SplitName(source="Attendee", part="last"),
            "high",
            '"Attendee" holds names written "Last, First".',
        ),
        "phone": (
            ParsePhone(source="Mobile", default_region=None, region_source=None),
            "low",
            '"Mobile" holds phone numbers, but no country code and no country column.',
        ),
        "company": (Copy(source="Organisation"), "high", '"Organisation" holds company names.'),
        "job_title": (Copy(source="Job"), "high", '"Job" holds job titles.'),
        "signup_date": (
            ParseDate(source="Registered", formats=["%Y-%m-%d"]),
            "high",
            '"Registered" holds dates.',
        ),
        "contract_value": (
            ParseNumber(source="Contract (EUR)", decimal=",", thousands="."),
            "high",
            '"Contract (EUR)" holds amounts written the European way.',
        ),
    }
)


def files() -> dict[str, bytes]:
    made = {
        "messy_crm.csv": messy_crm(),
        "messy_crm_next_month.csv": next_month(),
        "events_export.xlsx": events_export(),
    }
    for name, sample, fields in [
        ("messy_crm", "messy_crm.csv", CRM_RECIPE),
        ("events_export", "events_export.xlsx", EVENTS_RECIPE),
    ]:
        columns = read_table(made[sample], LIMITS).headers
        checked = make_recipe(fields, columns)
        saved = {"columns": columns, "fields": [m.model_dump() for m in checked.fields]}
        made[f"recipes/{name}.json"] = (
            json.dumps(saved, indent=1, ensure_ascii=False) + "\n"
        ).encode()
    return made


def write(root: Path = SAMPLES) -> None:
    (root / "recipes").mkdir(parents=True, exist_ok=True)
    for name, content in files().items():
        (root / name).write_bytes(content)


if __name__ == "__main__":
    write()
