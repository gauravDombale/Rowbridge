"""Reads CSV, TSV and XLSX files into headers and rows of strings."""

import csv
import io
import re
import zipfile
import zlib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal
from xml.parsers import expat

from charset_normalizer import from_bytes
from python_calamine import CalamineError, CalamineWorkbook

from rowbridge.core.schema import is_blank

MAX_UNPACKED_BYTES = 50 * 1024 * 1024
# The reader makes room for the whole rectangle around the used cells, so one stray cell far away
# would take gigabytes. The largest file within the limits has 300,000 cells
MAX_SHEET_CELLS = 500_000
HEADER_SEARCH_ROWS = 10
DELIMITERS = ",;\t|"
# What spreadsheet files are saved as in practice, commonest first. charset-normalizer knows many
# more, and short files often fit several of them equally well
ENCODINGS = (
    "cp1252", "cp1250", "cp1251", "cp1253", "cp1254", "cp1255", "cp1256", "mac_roman", "koi8_r",
    "cp932", "gb18030", "big5", "euc_kr",
)  # fmt: skip
CLOSE_CALL = 0.05
ASCII = frozenset(map(chr, range(128)))
WINDOWS_SIGNS = frozenset("€£¥\u2018\u2019\u201c\u201d\u2013\u2014\u2026\u00a0°©®™")

# Old Excel, PDF, PNG, JPEG, GIF, gzip, empty zip, RAR, 7z and programs
BINARY_STARTS = (
    b"\xd0\xcf\x11\xe0",
    b"%PDF",
    b"\x89PNG",
    b"\xff\xd8\xff",
    b"GIF8",
    b"\x1f\x8b",
    b"PK\x05\x06",
    b"Rar!",
    b"7z\xbc\xaf",
    b"\x7fELF",
    b"MZ",
)

UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")

type FileKind = Literal["csv", "xlsx"]
type Cell = str | int | float | bool | date | datetime | time | timedelta | None

MESSAGES = {
    "file_too_large": "The file is over the size limit.",
    "too_many_rows": "The file has too many rows.",
    "too_many_columns": "The file has too many columns.",
    "unsupported_file": "Only CSV, TSV and XLSX files can be imported.",
    "unreadable_file": "The file could not be read. Save it again and try once more.",
    "empty_file": "The file has no rows of data.",
}


class ReadError(Exception):
    """A file that cannot be imported. `code` is one of the API's error codes."""

    def __init__(self, code: str) -> None:
        super().__init__(MESSAGES[code])
        self.code = code


@dataclass(frozen=True)
class Limits:
    max_bytes: int
    max_rows: int
    max_columns: int


@dataclass(frozen=True)
class Table:
    kind: FileKind
    headers: list[str]
    rows: list[dict[str, str]]
    row_numbers: list[int]
    """Where each row was in the file, counting from 1, as a spreadsheet program shows it."""
    skipped_rows: int
    """Rows above the header."""
    guessed_encoding: str | None = None
    """Set when the file does not say how its text is encoded, so accents may be wrong."""


def read_table(data: bytes, limits: Limits) -> Table:
    if len(data) > limits.max_bytes:
        raise ReadError("file_too_large")
    if not data.strip():
        raise ReadError("empty_file")
    if detect_kind(data) == "xlsx":
        return _build_table("xlsx", _read_xlsx(data, limits), limits)
    text, guessed_encoding = _decode(data)
    return _build_table("csv", _read_csv(text), limits, guessed_encoding)


def detect_kind(data: bytes) -> FileKind:
    """Goes by the file's first bytes, never by its name."""
    if data.startswith(b"PK\x03\x04"):
        return "xlsx"
    if data.startswith(BINARY_STARTS):
        raise ReadError("unsupported_file")
    if b"\x00" in data and not data.startswith(UTF16_MARKS):
        raise ReadError("unsupported_file")
    return "csv"


def _read_csv(text: str) -> list[list[str]]:
    try:
        # Strict, because a stray quote would otherwise swallow the rows after it in silence
        return list(
            csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text), strict=True)
        )
    except csv.Error as problem:
        raise ReadError("unreadable_file") from problem


def _decode(data: bytes) -> tuple[str, str | None]:
    """The text, and the encoding's name when it had to be guessed."""
    marked = "utf-16" if data.startswith(UTF16_MARKS) else "utf-8-sig"
    try:
        # Valid UTF-8 is never another encoding by accident, so there is nothing to detect
        return data.decode(marked), None
    except UnicodeDecodeError:
        # Detection needs letters. A file whose only special characters are signs has none
        if set(data.decode("cp1252", errors="replace")) - ASCII <= WINDOWS_SIGNS:
            return data.decode("cp1252"), "cp1252"
        matches = list(from_bytes(data, cp_isolation=list(ENCODINGS)))
    if not matches:
        raise ReadError("unreadable_file")
    limit = min(match.chaos for match in matches) + CLOSE_CALL
    likely = {name for m in matches if m.chaos <= limit for name in m.could_be_from_charset}
    encoding = min(likely & set(ENCODINGS), key=ENCODINGS.index, default=matches[0].encoding)
    return data.decode(encoding), encoding


def _delimiter(text: str) -> str:
    sample = text[:16384]
    try:
        return csv.Sniffer().sniff(sample, delimiters=DELIMITERS).delimiter
    except csv.Error:
        # One column, or nothing regular. Use the commonest candidate, or a comma
        return max(DELIMITERS, key=sample.count)


def _read_xlsx(data: bytes, limits: Limits) -> list[list[str]]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if sum(entry.file_size for entry in entries) > MAX_UNPACKED_BYTES:
                raise ReadError("file_too_large")
            if "xl/workbook.xml" not in archive.namelist():
                raise ReadError("unsupported_file")
            for entry in entries:
                if entry.filename.lower().endswith(".xml"):
                    _check_sheet_size(archive.read(entry), limits)
        workbook = CalamineWorkbook.from_filelike(io.BytesIO(data))
        sheet = workbook.get_sheet_by_index(0)
        grid = sheet.to_python(skip_empty_area=False)
    except (
        zipfile.BadZipFile, zlib.error, expat.ExpatError, CalamineError, IndexError, ValueError,
        NotImplementedError, RuntimeError,
    ) as problem:  # fmt: skip
        raise ReadError("unreadable_file") from problem
    return [[cell_text(cell) for cell in row] for row in grid]


def _check_sheet_size(xml: bytes, limits: Limits) -> None:
    """Refuses a sheet whose used cells lie too far apart. Other parts of a workbook pass."""
    last_row = last_column = row = column = 0

    def start(name: str, attributes: dict[str, str]) -> None:
        nonlocal last_row, last_column, row, column
        match name.rpartition(":")[2]:
            case "row":
                row, column = int(attributes.get("r", row + 1)), 0
            case "c":
                letters = attributes.get("r", "").rstrip("0123456789")
                digits = attributes.get("r", "")[len(letters) :]
                column = _column_number(letters) if letters else column + 1
                row = int(digits) if digits else row
            case "v" | "is":
                # Only cells with a value count. Empty ones can be formatted down to the last row
                last_row, last_column = max(last_row, row), max(last_column, column)
            case _:
                pass

    parser = expat.ParserCreate()
    parser.StartElementHandler = start
    parser.Parse(xml, True)
    if last_row * last_column > MAX_SHEET_CELLS:
        too_wide = last_column > limits.max_columns
        raise ReadError("too_many_columns" if too_wide else "too_many_rows")


def _column_number(letters: str) -> int:
    """1 for A and 28 for AB."""
    number = 0
    for letter in letters.upper():
        number = number * 26 + ord(letter) - ord("A") + 1
    return number


def cell_text(cell: Cell) -> str:
    """Excel's typed cells as text: ISO dates, and whole numbers without `.0`."""
    match cell:
        case None:
            return ""
        case bool():
            return "true" if cell else "false"
        case float():
            return str(int(cell)) if cell.is_integer() and abs(cell) < 1e15 else repr(cell)
        case datetime():
            midnight = cell.time() == time()
            return (
                cell.date().isoformat() if midnight else cell.isoformat(sep=" ", timespec="seconds")
            )
        case date():
            return cell.isoformat()
        case _:
            return str(cell)


def _build_table(
    kind: FileKind, grid: list[list[str]], limits: Limits, guessed_encoding: str | None = None
) -> Table:
    if any("\x00" in cell for row in grid for cell in row):
        raise ReadError("unreadable_file")
    grid = [[cell.strip() for cell in row] for row in grid]
    header_at = _find_header(grid)
    if header_at is None:
        raise ReadError("empty_file")
    body = [(i + 1, row) for i, row in enumerate(grid) if i > header_at and any(row)]
    if not body:
        raise ReadError("empty_file")
    if len(body) > limits.max_rows:
        raise ReadError("too_many_rows")

    # A row can be longer than the header. Its extra cells get a column too, so nothing is lost
    width = max(_used_width(row) for row in [grid[header_at], *(row for _, row in body)])
    if width > limits.max_columns:
        raise ReadError("too_many_columns")
    headers = name_headers(_pad(grid[header_at], width))
    return Table(
        kind=kind,
        headers=headers,
        rows=[dict(zip(headers, _pad(row, width), strict=True)) for _, row in body],
        row_numbers=[number for number, _ in body],
        skipped_rows=header_at,
        guessed_encoding=guessed_encoding,
    )


def _find_header(grid: list[list[str]]) -> int | None:
    """The first row among the first ten with the most non-blank cells.

    Rows holding an email address or a date are data, so they only count when nothing else is left.
    Without that, one blank header would make the first full row of data look like the header.
    """
    counts = {i: sum(map(bool, row)) for i, row in enumerate(grid[:HEADER_SEARCH_ROWS]) if any(row)}
    if not counts:
        return None
    names_only = {i: n for i, n in counts.items() if not any(map(_is_data, grid[i]))}
    candidates = names_only or counts
    return max(candidates, key=lambda i: (candidates[i], -i))


def _is_data(cell: str) -> bool:
    return re.fullmatch(r"\S+@\S+\.\S+|\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}", cell) is not None


def _used_width(row: list[str]) -> int:
    return max((i for i, cell in enumerate(row, start=1) if cell), default=0)


def _pad(row: list[str], width: int) -> list[str]:
    return [*row, *[""] * (width - len(row))][:width]


def name_headers(cells: list[str]) -> list[str]:
    """Names blank headers `column_3` and makes repeated ones unique with `_2`."""
    names = [
        " ".join(cell.split()) if not is_blank(cell) else f"column_{position}"
        for position, cell in enumerate(cells, start=1)
    ]
    taken = {name.lower() for name in names}
    seen: set[str] = set()
    result = []
    for name in names:
        unique, count = name, 2
        while unique.lower() in seen or (unique != name and unique.lower() in taken):
            unique, count = f"{name}_{count}", count + 1
        seen.add(unique.lower())
        result.append(unique)
    return result
