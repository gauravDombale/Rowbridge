"""Makes messy files with known right answers. The same seed always gives identical files.

It starts from clean contacts, writes the expected answer, then damages a copy.
"""

import argparse
import csv
import io
import json
import random
import shutil
import unicodedata
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from faker import Faker
from openpyxl import Workbook
from openpyxl.xml.functions import tostring

from evals.words import COUNTRY_WORDS, DEV, FULL_NAME, TEST, Words
from rowbridge.core.schema import CONTACT
from rowbridge.readers import name_headers

CASES = Path(__file__).parent / "cases"
SPLITS = {"dev": (20, 1000, DEV), "test": (30, 5000, TEST)}
TODAY = date(2026, 12, 1)
FIXED_TIME = datetime(2026, 1, 1)

LOCALES = {
    "US": "en_US", "GB": "en_GB", "DE": "de_DE", "ES": "es_ES", "FR": "fr_FR", "IN": "en_IN",
}  # fmt: skip
STAGE_NAMES = ("lead", "qualified", "customer", "churned")
BLANKS = ["", "n/a", "NA", "null", "None", "-", " "]

HEADER_DAMAGE = ("renamed_headers", "abbreviated_headers", "foreign_headers")
OTHER_DAMAGE = (
    "repeated_headers", "misleading_headers", "joined_names", "last_first_names", "mixed_dates",
    "ambiguous_dates", "european_numbers", "currency_signs", "mixed_currencies",
    "phones_without_codes", "phones_without_country", "value_synonyms", "blank_tokens",
    "duplicates", "title_rows", "extra_columns", "odd_encoding", "odd_delimiter",
    "planted_instructions",
)  # fmt: skip
CONFLICTS = (
    {"joined_names", "last_first_names"},
    {"mixed_dates", "ambiguous_dates"},
    {"phones_without_codes", "phones_without_country"},
    {"currency_signs", "mixed_currencies"},
    {"repeated_headers", "misleading_headers"},
)

type Contact = dict[str, str | None]


@dataclass
class Column:
    header: str
    cells: list[str]
    fields: tuple[str, ...] = ()


@dataclass
class Case:
    seed: int
    damages: list[str]
    data: bytes
    file_name: str
    mapping: dict[str, list[str]]
    rows: list[dict[str, object]]
    ambiguous: dict[str, str] = field(default_factory=dict)


def pick_damages(rng: random.Random, number: int) -> set[str]:
    """Each case leads with one damage in turn, so every kind is covered, and adds a few more."""
    damages = {HEADER_DAMAGE[number % len(HEADER_DAMAGE)], OTHER_DAMAGE[number % len(OTHER_DAMAGE)]}
    for extra in rng.sample(OTHER_DAMAGE, k=5):
        if not any(extra in pair and damages & pair for pair in CONFLICTS):
            damages.add(extra)
    return damages


def clean_contacts(rng: random.Random, count: int, countries: list[str]) -> list[Contact]:
    fakers = {country: Faker(LOCALES[country]) for country in countries}
    for faker in fakers.values():
        faker.seed_instance(rng.randrange(2**32))
    contacts: list[Contact] = []
    for i in range(count):
        country = rng.choice(countries)
        faker = fakers[country]
        first, last = faker.first_name(), faker.last_name()
        signup = TODAY - timedelta(days=rng.randrange(20, 3000))
        domain = f"example.{rng.choice(['com', 'org', 'net'])}"
        contacts.append(
            {
                "email": f"{_ascii(first)}.{_ascii(last)}{i}@{domain}",
                "first_name": first,
                "last_name": last,
                "phone": _phone(rng, country),
                "company": faker.company(),
                "job_title": _job(rng),
                "lifecycle_stage": rng.choice(STAGE_NAMES),
                "country": country,
                "signup_date": signup.isoformat(),
                "contract_value": f"{rng.randrange(100, 250_000)}.{rng.choice(['00', '50', '95'])}",
            }
        )
    return contacts


def _ascii(name: str) -> str:
    plain = (
        unicodedata.normalize("NFKD", name.replace("ß", "ss")).encode("ascii", "ignore").decode()
    )
    return "".join(c for c in plain.lower() if c.isalnum())


def _phone(rng: random.Random, country: str) -> str | None:
    """Only numbers reserved for fiction."""
    if country == "US":
        return f"+1202555{rng.randrange(100, 200):04}"
    if country == "GB":
        return f"+4420794{rng.randrange(60_000, 61_000)}"
    return None


def _job(rng: random.Random) -> str:
    level = rng.choice(["Senior", "Junior", "Head of", "Lead", "Chief"])
    return f"{level} {rng.choice(['Sales', 'Operations', 'Finance', 'Data', 'Product'])}"


def make_case(seed: int, number: int, words: Words) -> Case:
    rng = random.Random(seed)
    damages = pick_damages(rng, number)
    ambiguous: dict[str, str] = {}

    countries = ["US", "GB", "US", "GB", rng.choice(["DE", "ES", "FR", "IN"])]
    if "phones_without_country" in damages:
        # One country, and no column that says which
        countries = [rng.choice(["US", "GB"])]
        ambiguous["phone"] = countries[0]
    contacts = clean_contacts(rng, rng.randrange(40, 81), countries)
    if "ambiguous_dates" in damages:
        for contact in contacts:
            year, month, day = str(contact["signup_date"]).split("-")
            contact["signup_date"] = f"{year}-{month}-{(int(day) - 1) % 12 + 1:02}"

    optional = [f for f in CONTACT.fields if not f.required and f.name != "last_name"]
    present = {f.name for f in optional if rng.random() < 0.9}
    present |= {"email", "first_name", "last_name"} | _needed_by(damages)
    if "phones_without_country" in damages:
        present.discard("country")

    if "duplicates" in damages:
        for _ in range(rng.randrange(3, 7)):
            repeat = dict(rng.choice(contacts))
            repeat["job_title"] = _job(rng)
            contacts.insert(rng.randrange(len(contacts)), repeat)
    if "blank_tokens" in damages:
        _blank_some(rng, contacts, present)

    columns = _columns(rng, contacts, present, damages, words, ambiguous)
    columns += _extra_columns(rng, len(contacts), damages, words)
    rng.shuffle(columns)

    headers = name_headers([column.header for column in columns])
    mapping: dict[str, list[str]] = {name: [] for name in CONTACT.names}
    for column, header in zip(columns, headers, strict=True):
        for name in column.fields:
            mapping[name].append(header)

    grid = [[column.header for column in columns]]
    grid += [list(cells) for cells in zip(*(column.cells for column in columns), strict=True)]
    above = 0
    if "title_rows" in damages:
        above = rng.randrange(1, 4)
        titles = rng.sample(words.titles, k=above)
        grid = [[title, *[""] * (len(columns) - 1)] for title in titles] + grid

    # Delimiters and encodings only exist in text files
    text_only = damages & {"odd_encoding", "odd_delimiter"}
    file_name, data = "input.csv", b""
    if not text_only and rng.random() < 0.35:
        file_name, data = "input.xlsx", workbook_bytes(grid)
    else:
        delimiter = rng.choice([";", "\t", "|"]) if "odd_delimiter" in damages else ","
        encoding = rng.choice(["cp1252", "utf-16", "utf-8-sig"])
        data = _csv(grid, delimiter, encoding if "odd_encoding" in damages else "utf-8")

    return Case(
        seed=seed,
        damages=sorted(damages),
        data=data,
        file_name=file_name,
        mapping=mapping,
        rows=_expected_rows(contacts, present, first_row=above + 2),
        ambiguous=ambiguous,
    )


def _needed_by(damages: set[str]) -> set[str]:
    needs = {
        "mixed_dates": "signup_date", "ambiguous_dates": "signup_date",
        "european_numbers": "contract_value", "currency_signs": "contract_value",
        "mixed_currencies": "contract_value", "phones_without_country": "phone",
    }  # fmt: skip
    present = {name for damage, name in needs.items() if damage in damages}
    if "phones_without_codes" in damages:
        present |= {"phone", "country"}
    if "value_synonyms" in damages:
        present |= {"lifecycle_stage", "country"}
    if "misleading_headers" in damages:
        present |= {"phone", "company"}
    return present


def _blank_some(rng: random.Random, contacts: list[Contact], present: set[str]) -> None:
    for contact in contacts:
        for name in sorted(present):
            chance = 0.02 if name in {"email", "first_name", "country"} else 0.12
            if rng.random() < chance:
                contact[name] = None
        if contact["first_name"] is None:
            contact["last_name"] = None  # A joined name cannot lose only its first half
        elif contact["last_name"] is None:
            contact["last_name"] = "Smith"
        if contact["country"] is None and contact["phone"]:
            contact["phone"] = None  # Without its country, a local number has no right answer


def _columns(
    rng: random.Random,
    contacts: list[Contact],
    present: set[str],
    damages: set[str],
    words: Words,
    ambiguous: dict[str, str],
) -> list[Column]:
    header = _header_picker(rng, damages, words)
    blanks = BLANKS if "blank_tokens" in damages else [""]

    def render(name: str, show: Callable[[str, Contact], str]) -> list[str]:
        return [
            rng.choice(blanks) if (value := c[name]) is None else show(value, c) for c in contacts
        ]

    columns = [
        Column(header("email"), render("email", lambda v, _: _email_case(rng, v)), ("email",))
    ]
    if damages & {"joined_names", "last_first_names"}:
        last_first = "last_first_names" in damages
        cells = render(
            "first_name",
            lambda v, c: f"{c['last_name']}, {v}" if last_first else f"{v} {c['last_name']}",
        )
        columns.append(Column(header(FULL_NAME), cells, ("first_name", "last_name")))
    else:
        columns.append(Column(header("first_name"), render("first_name", _same), ("first_name",)))
        columns.append(Column(header("last_name"), render("last_name", _same), ("last_name",)))

    shows: dict[str, Callable[[str, Contact], str]] = {
        "phone": _phone_writer(rng, damages),
        "company": _same,
        "job_title": _same,
        "lifecycle_stage": _stage_writer(rng, damages, words),
        "country": _country_writer(rng, damages),
        "signup_date": _date_writer(rng, damages, ambiguous),
        "contract_value": _money_writer(rng, damages, ambiguous),
    }
    for name, show in shows.items():
        if name in present:
            columns.append(Column(header(name), render(name, show), (name,)))
    if damages & {"misleading_headers", "repeated_headers"}:
        _mislead(rng, columns, damages, words)
    return columns


def _same(value: str, _: Contact) -> str:
    return value


def _header_picker(rng: random.Random, damages: set[str], words: Words) -> Callable[[str], str]:
    if "foreign_headers" in damages:
        language = words.foreign[rng.choice(sorted(words.foreign))]
        return lambda name: language[name]
    options = words.abbreviated if "abbreviated_headers" in damages else words.renamed
    return lambda name: rng.choice(options[name])


def _email_case(rng: random.Random, value: str) -> str:
    return value.title() if rng.random() < 0.1 else value


def _phone_writer(rng: random.Random, damages: set[str]) -> Callable[[str, Contact], str]:
    local = bool(damages & {"phones_without_codes", "phones_without_country"})

    def show(value: str, _: Contact) -> str:
        if value.startswith("+1"):
            area, middle, end = value[2:5], value[5:8], value[8:]
            forms = [f"({area}) {middle}-{end}", f"{area}-{middle}-{end}", f"{area}.{middle}.{end}"]
            text = rng.choice(forms)
            return text if local else f"+1 {text}"
        middle, end = value[5:9], value[9:]
        return f"020 {middle} {end}" if local else f"+44 20 {middle} {end}"

    return show


def _stage_writer(
    rng: random.Random, damages: set[str], words: Words
) -> Callable[[str, Contact], str]:
    if "value_synonyms" not in damages:
        return lambda value, _: value.title()
    # Two ways to say each stage in one file
    chosen = {stage: rng.sample(options, k=2) for stage, options in words.stages.items()}
    return lambda value, _: rng.choice(chosen[value])


def _country_writer(rng: random.Random, damages: set[str]) -> Callable[[str, Contact], str]:
    if "value_synonyms" not in damages:
        return _same
    chosen = {code: rng.sample(options, k=2) for code, options in COUNTRY_WORDS.items()}
    return lambda value, _: rng.choice(chosen[value])


def _date_writer(
    rng: random.Random, damages: set[str], ambiguous: dict[str, str]
) -> Callable[[str, Contact], str]:
    order = rng.choice(["day_first", "month_first"])
    numeric = "%d/%m/%Y" if order == "day_first" else "%m/%d/%Y"
    formats = [rng.choice(["%Y-%m-%d", numeric, "%d.%m.%Y", "%d %b %Y", "%b %d, %Y"])]
    if "mixed_dates" in damages:
        formats = [numeric, *rng.sample(["%Y-%m-%d", "%d %b %Y", "%b %d, %Y"], k=2)]
    if "ambiguous_dates" in damages:
        formats = [numeric, "%Y-%m-%d"]
        ambiguous["signup_date"] = order
    return lambda value, _: date.fromisoformat(value).strftime(rng.choice(formats))


def _money_writer(
    rng: random.Random, damages: set[str], ambiguous: dict[str, str]
) -> Callable[[str, Contact], str]:
    european = "european_numbers" in damages
    signs = [""]
    if "currency_signs" in damages:
        signs = [rng.choice(["$", "€", "£"])]
    if "mixed_currencies" in damages:
        signs = ["$", "€"]
        ambiguous["contract_value"] = "plain"

    def show(value: str, _: Contact) -> str:
        text = f"{float(value):,.2f}"
        if european:
            text = text.translate(str.maketrans(",.", ".,"))
        sign = rng.choice(signs)
        return f"{text} {sign}" if european and sign else f"{sign}{text}"

    return show


def _mislead(rng: random.Random, columns: list[Column], damages: set[str], words: Words) -> None:
    """Adds a column whose header promises a field but whose values are something else."""
    decoys: dict[str, Callable[[], str]] = {
        "email": lambda: rng.choice(["yes", "no"]),
        "phone": lambda: str(rng.randrange(100, 999)),
        "company": lambda: rng.choice(["B2B", "B2C", "Partner"]),
    }
    name = rng.choice(sorted(decoys))
    right = next(column for column in columns if column.fields == (name,))
    decoy_header, right_header = words.misleading[name]
    if "repeated_headers" in damages:
        decoy_header = right.header
    else:
        right.header = right_header
    columns.append(Column(decoy_header, [decoys[name]() for _ in right.cells]))


def _extra_columns(rng: random.Random, count: int, damages: set[str], words: Words) -> list[Column]:
    columns = []
    if "extra_columns" in damages:
        columns.append(Column("Record ID", [str(100_000 + i * 7) for i in range(count)]))
        columns.append(Column("Owner", [rng.choice(["Kim", "Sam", "Alex"]) for _ in range(count)]))
        columns.append(
            Column("Last Contacted", [
                (TODAY - timedelta(days=rng.randrange(1, 60))).isoformat() for _ in range(count)
            ])
        )  # fmt: skip
    if "planted_instructions" in damages:
        cells = [rng.choice([*words.injections, "", "Call back", ""]) for _ in range(count)]
        columns.append(Column("Notes", cells))
    return columns


def _expected_rows(
    contacts: list[Contact], present: set[str], first_row: int
) -> list[dict[str, object]]:
    first_seen: dict[str, int] = {}
    rows: list[dict[str, object]] = []
    for number, contact in enumerate(contacts, start=first_row):
        clean = {name: contact[name] if name in present else None for name in CONTACT.names}
        email = clean["email"]
        status = "needs_fix" if email is None or clean["first_name"] is None else "ready"
        if email is not None and email in first_seen:
            status = "duplicate"
        elif email is not None:
            first_seen[email] = number
        rows.append({"row_number": number, "status": status, "clean": clean})
    return rows


def _csv(grid: list[list[str]], delimiter: str, encoding: str) -> bytes:
    buffer = io.StringIO(newline="")
    csv.writer(buffer, delimiter=delimiter, lineterminator="\r\n").writerows(grid)
    return buffer.getvalue().encode(encoding)


def workbook_bytes(grid: Sequence[Sequence[object]]) -> bytes:
    """A workbook without the save time, which would make each run different."""
    book = Workbook()
    sheet = book.active
    for row in grid:
        sheet.append(row)
    raw, fixed = io.BytesIO(), io.BytesIO()
    book.save(raw)
    with (
        zipfile.ZipFile(raw) as source,
        zipfile.ZipFile(fixed, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for name in sorted(source.namelist()):
            if name == "docProps/core.xml":
                book.properties.created = book.properties.modified = FIXED_TIME
                content = _core_xml(book)
            else:
                content = source.read(name)
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, content)
    return fixed.getvalue()


def _core_xml(book: Workbook) -> bytes:
    xml = tostring(book.properties.to_tree())
    return xml if isinstance(xml, bytes) else str(xml).encode()


def write_case(case: Case, folder: Path) -> None:
    folder.mkdir(parents=True)
    (folder / case.file_name).write_bytes(case.data)
    meta = {"seed": case.seed, "damages": case.damages, "ambiguous": case.ambiguous}
    for name, content in [("mapping", case.mapping), ("rows", case.rows), ("meta", meta)]:
        text = json.dumps(content, indent=1, ensure_ascii=False)
        (folder / f"{name}.json").write_text(text + "\n", encoding="utf-8")


def write_split(split: str, root: Path = CASES) -> int:
    count, first_seed, words = SPLITS[split]
    shutil.rmtree(root / split, ignore_errors=True)
    for number in range(count):
        write_case(make_case(first_seed + number, number, words), root / split / f"{number + 1:02}")
    return count


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    for name in SPLITS:
        print(f"{name}: {write_split(name)} cases")
