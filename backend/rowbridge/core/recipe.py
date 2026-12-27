"""Recipes: the mapping from a customer's columns to the target format, as data and not code."""

import hashlib
import json
import re
from collections.abc import Iterable
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from rowbridge.core.schema import CONTACT, COUNTRY_CODES, Kind, is_blank

MAX_FORMATS = 12
MAX_PAIRS = 200
MAX_SOURCES = 5
MAX_CODE_CHARS = 4000
SEPARATORS = {"", ",", ".", " ", "'"}
DATE_DIRECTIVES = set("dmYybBHIMSpfaA%")


def _every_key_required(schema: dict[str, Any]) -> None:
    """Otherwise `kind` would be optional for the model, and an operation could lack its name."""
    schema["required"] = list(schema["properties"])
    for value in schema["properties"].values():
        value.pop("default", None)


class _Model(BaseModel):
    # Structured output needs closed objects
    model_config = ConfigDict(extra="forbid", json_schema_extra=_every_key_required)


class Unmapped(_Model):
    kind: Literal["unmapped"] = "unmapped"


class Copy(_Model):
    kind: Literal["copy"] = "copy"
    source: str


class Concat(_Model):
    kind: Literal["concat"] = "concat"
    sources: list[str]
    separator: str


class SplitPart(_Model):
    kind: Literal["split_part"] = "split_part"
    source: str
    separator: str
    index: int


class SplitName(_Model):
    kind: Literal["split_name"] = "split_name"
    source: str
    part: Literal["first", "last"]


class ParseDate(_Model):
    kind: Literal["parse_date"] = "parse_date"
    source: str
    formats: list[str]


class ParseNumber(_Model):
    kind: Literal["parse_number"] = "parse_number"
    source: str
    decimal: Literal[".", ","]
    thousands: str


class ParsePhone(_Model):
    kind: Literal["parse_phone"] = "parse_phone"
    source: str
    default_region: str | None
    region_source: Literal["country"] | None


class ValuePair(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)

    from_: str = Field(alias="from")
    to: str | None


class MapValues(_Model):
    kind: Literal["map_values"] = "map_values"
    source: str
    pairs: list[ValuePair]


class PythonCode(_Model):
    kind: Literal["python"] = "python"
    sources: list[str]
    code: str


type SafeOp = Annotated[
    Unmapped
    | Copy
    | Concat
    | SplitPart
    | SplitName
    | ParseDate
    | ParseNumber
    | ParsePhone
    | MapValues,
    Field(discriminator="kind"),
]
type Op = Annotated[
    Unmapped
    | Copy
    | Concat
    | SplitPart
    | SplitName
    | ParseDate
    | ParseNumber
    | ParsePhone
    | MapValues
    | PythonCode,
    Field(discriminator="kind"),
]
type Confidence = Literal["high", "medium", "low"]


class FieldMapping(_Model):
    target: str
    op: Op
    confidence: Confidence
    evidence: str
    alternatives: list[str]

    @property
    def sources(self) -> list[str]:
        return op_sources(self.op)


def op_sources(op: Op) -> list[str]:
    match op:
        case Unmapped():
            return []
        case Concat() | PythonCode():
            return list(op.sources)
        case _:
            return [op.source]


class Recipe(BaseModel):
    """A checked recipe: one usable mapping for every target field, in schema order.

    Pass the file's column names as validation context: `{"columns": [...]}`.
    """

    fields: list[FieldMapping]

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> Self:
        columns = set(info.context["columns"]) if info.context else None
        by_target = {mapping.target: mapping for mapping in self.fields}
        if len(by_target) != len(self.fields) or set(by_target) != set(CONTACT.names):
            raise ValueError("a recipe needs exactly one mapping for each target field")
        self.fields = [by_target[name] for name in CONTACT.names]
        for mapping in self.fields:
            if problem := _op_problem(mapping, columns):
                raise ValueError(f"{mapping.target}: {problem}")
            if columns is not None:
                mapping.alternatives = [
                    name
                    for name in dict.fromkeys(mapping.alternatives)
                    if name in columns and name not in mapping.sources
                ]
        return self

    def get(self, target: str) -> FieldMapping:
        return next(mapping for mapping in self.fields if mapping.target == target)

    def replace(self, changed: FieldMapping) -> Recipe:
        fields = [changed if m.target == changed.target else m for m in self.fields]
        return Recipe.model_construct(fields=fields)


def make_recipe(fields: Iterable[FieldMapping], columns: Iterable[str]) -> Recipe:
    """Checks mappings against the file's columns. Raises pydantic's ValidationError."""
    data = {"fields": [mapping.model_dump() for mapping in fields]}
    return Recipe.model_validate(data, context={"columns": list(columns)})


def _op_problem(mapping: FieldMapping, columns: set[str] | None) -> str | None:
    op = mapping.op
    kind = CONTACT.field(mapping.target).kind
    if columns is not None and (unknown := [s for s in op_sources(op) if s not in columns]):
        return f"no such column: {unknown[0]!r}"
    match op:
        case Concat() | PythonCode() if not 1 <= len(op.sources) <= MAX_SOURCES:
            return f"needs 1 to {MAX_SOURCES} sources"
        case PythonCode() if len(op.code) > MAX_CODE_CHARS:
            return "the code is too long"
        case SplitPart() if not op.separator or not -10 <= op.index <= 10:
            return "needs a separator and an index from -10 to 10"
        case ParseDate():
            if kind is not Kind.DATE:
                return "parse_date only fits a date field"
            if not 1 <= len(op.formats) <= MAX_FORMATS:
                return f"needs 1 to {MAX_FORMATS} date formats"
            return next((p for f in op.formats if (p := _format_problem(f))), None)
        case ParseNumber():
            if kind is not Kind.MONEY:
                return "parse_number only fits a number field"
            if op.thousands not in SEPARATORS or op.thousands == op.decimal:
                return "the thousands separator is not usable"
        case ParsePhone():
            if kind is not Kind.PHONE:
                return "parse_phone only fits a phone field"
            if op.default_region is not None and op.default_region not in COUNTRY_CODES:
                return f"unknown region {op.default_region!r}"
        case MapValues():
            if len(op.pairs) > MAX_PAIRS:
                return "too many value pairs"
            keys = [normal_key(pair.from_) for pair in op.pairs]
            if len(set(keys)) != len(keys):
                return "a value is mapped twice"
        case _:
            pass
    return None


def _format_problem(date_format: str) -> str | None:
    directives = re.findall(r"%(.?)", date_format, flags=re.DOTALL)
    if any(d not in DATE_DIRECTIVES or d == "" for d in directives):
        return f"unsupported date format {date_format!r}"
    has_all = (
        "d" in directives
        and any(m in directives for m in "mbB")
        and any(y in directives for y in "yY")
    )
    repeated = any(directives.count(d) > 1 for d in set(directives) - {"%"})
    if not has_all or repeated or ("y" in directives and "Y" in directives):
        return f"a date format needs one day, one month and one year: {date_format!r}"
    if sum(m in directives for m in "mbB") > 1:
        return f"a date format needs one month: {date_format!r}"
    return None


def normal_key(value: str) -> str:
    return value.strip().lower()


def source_key(value: str) -> str | None:
    """How `map_values` looks a cell up. Blank cells have no key."""
    return None if is_blank(value) else normal_key(value)


def fingerprint(headers: Iterable[str]) -> str:
    """Identifies files with the same columns, in any order, for one target format version."""
    names = sorted(header.strip().lower() for header in headers)
    return hashlib.sha256(json.dumps([CONTACT.version, names]).encode()).hexdigest()


def fit_columns(mappings: Iterable[FieldMapping], columns: Iterable[str]) -> list[FieldMapping]:
    """The saved mappings with this file's own spelling of each column name.

    Equal fingerprints still allow other capitals and spaces. Generated code names the columns it
    reads, so a mapping with code whose columns changed raises ValueError.
    """
    names = list(columns)
    by_key = {normal_key(name): name for name in reversed(names)}

    def current(name: str) -> str:
        return name if name in names else by_key.get(normal_key(name), name)

    fitted = []
    for mapping in mappings:
        content = mapping.model_dump()
        op = content["op"]
        if "source" in op:
            op["source"] = current(op["source"])
        if "sources" in op:
            op["sources"] = [current(name) for name in op["sources"]]
        content["alternatives"] = [current(name) for name in content["alternatives"]]
        found = FieldMapping.model_validate(content)
        if isinstance(mapping.op, PythonCode) and found.sources != mapping.sources:
            raise ValueError("generated code names columns that are spelled differently now")
        fitted.append(found)
    return fitted
