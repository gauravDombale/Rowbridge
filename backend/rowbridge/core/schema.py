"""The target format, defined once as data. The agent, checks, web app and evals all read it."""

from dataclasses import dataclass
from enum import StrEnum

from phonenumbers.geodata.locale import LOCALE_DATA

BLANK_WORDS = frozenset({"", "n/a", "na", "null", "none", "-"})
LIFECYCLE_STAGES = ("lead", "qualified", "customer", "churned")

# ISO 3166-1 alpha-2 codes, with each country's names. The phone data marks a name that
# repeats another language's with "*", and holds four codes that ISO does not assign today.
COUNTRY_NAMES: dict[str, dict[str, str]] = {
    code: {language: name for language, name in names.items() if not name.startswith("*")}
    for code, names in LOCALE_DATA.items()
    if code not in {"AC", "AN", "TA", "XK"}
}
COUNTRY_CODES = frozenset(COUNTRY_NAMES)


class Kind(StrEnum):
    EMAIL = "email"
    TEXT = "text"
    PHONE = "phone"
    STAGE = "stage"
    COUNTRY = "country"
    DATE = "date"
    MONEY = "money"


@dataclass(frozen=True)
class TargetField:
    name: str
    label: str
    kind: Kind
    clean_form: str
    required: bool = False


@dataclass(frozen=True)
class TargetSchema:
    name: str
    version: str
    key: str
    fields: tuple[TargetField, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(field.name for field in self.fields)

    def field(self, name: str) -> TargetField:
        return next(field for field in self.fields if field.name == name)


CONTACT = TargetSchema(
    name="contact",
    version="contact-1",
    key="email",
    fields=(
        TargetField(
            "email", "Email", Kind.EMAIL, "Lowercase, valid syntax. Unique key", required=True
        ),
        TargetField(
            "first_name", "First name", Kind.TEXT, "Trimmed text, original capitals", required=True
        ),
        TargetField("last_name", "Last name", Kind.TEXT, "Trimmed text"),
        TargetField("phone", "Phone", Kind.PHONE, "E.164, such as +12025550123"),
        TargetField("company", "Company", Kind.TEXT, "Trimmed text"),
        TargetField("job_title", "Job title", Kind.TEXT, "Trimmed text"),
        TargetField(
            "lifecycle_stage",
            "Lifecycle stage",
            Kind.STAGE,
            "One of: lead, qualified, customer, churned",
        ),
        TargetField("country", "Country", Kind.COUNTRY, "ISO 3166-1 alpha-2, such as IN"),
        TargetField(
            "signup_date", "Signup date", Kind.DATE, "YYYY-MM-DD, from 1990-01-01 to today"
        ),
        TargetField(
            "contract_value",
            "Contract value",
            Kind.MONEY,
            "Decimal string with two places, zero or more",
        ),
    ),
)


def is_blank(value: str | None) -> bool:
    return value is None or value.strip().lower() in BLANK_WORDS
