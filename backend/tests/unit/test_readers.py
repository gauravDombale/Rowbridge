import io
import re
import zipfile
from collections.abc import Callable
from datetime import date, datetime, time

import pytest
from hypothesis import given
from hypothesis import strategies as st
from openpyxl import Workbook

from rowbridge.readers import Limits, ReadError, Table, cell_text, name_headers, read_table

LIMITS = Limits(max_bytes=2 * 1024 * 1024, max_rows=5000, max_columns=60)


def read(data: str | bytes, limits: Limits = LIMITS) -> Table:
    return read_table(data.encode() if isinstance(data, str) else data, limits)


def xlsx(*rows: list[object]) -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    for row in rows:
        sheet.append(row)
    book.create_sheet("Second").append(["ignored"])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def far_away(cell: str, value: str | None) -> bytes:
    """A small workbook with one more cell. Without a value the cell only has a format."""
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Email", "Name"])
    sheet.append(["a@example.com", "Ana"])
    sheet[cell] = value
    sheet[cell].number_format = "0.00"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def changed(workbook: bytes, change: Callable[[str], str]) -> bytes:
    """The workbook with its first sheet's XML edited."""
    result = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(workbook)) as old, zipfile.ZipFile(result, "w") as new:
        for name in old.namelist():
            content = old.read(name)
            if name == "xl/worksheets/sheet1.xml":
                content = change(content.decode()).encode()
            new.writestr(name, content)
    return result.getvalue()


def refused(data: str | bytes, limits: Limits = LIMITS) -> str:
    with pytest.raises(ReadError) as problem:
        read(data, limits)
    return problem.value.code


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_delimiters(delimiter: str) -> None:
    lines = [
        ["Email", "Name", "City"],
        ["a@example.com", "Ana", "Pune"],
        ["b@example.com", "Bo", ""],
    ]
    table = read("\n".join(delimiter.join(line) for line in lines))
    assert table.headers == ["Email", "Name", "City"]
    assert table.rows[0] == {"Email": "a@example.com", "Name": "Ana", "City": "Pune"}


TEXTS = {
    "french": "Prénom;Société\nZoë;Café Müller\nFrançois;Crème Brûlée à Genève\n",
    "german": "Vorname;Straße\nJürgen;Größe Köln GmbH\nBjörn;Übung\n",
    "spanish": "Nombre;Compañía\nJosé;Señales Muñoz\nÁngela;Logroño\n",
    "euro": "Name;Value\nAna;1.200,50 €\nBo;3,00 €\n",
    "russian": "Имя;Город\nАнна;Москва\nИван;Санкт-Петербург\n",
}


@pytest.mark.parametrize("repeat", [1, 20])
@pytest.mark.parametrize(
    ("language", "encoding"),
    [
        *((language, e) for language in TEXTS for e in ("utf-8", "utf-8-sig", "utf-16")),
        *((language, "cp1252") for language in ("french", "german", "spanish", "euro")),
        ("russian", "cp1251"),
    ],
)
def test_encodings(language: str, encoding: str, repeat: int) -> None:
    header, *lines = TEXTS[language].splitlines()
    table = read("\n".join([header, *lines * repeat]).encode(encoding))
    assert table.headers == header.split(";")
    assert [";".join(row.values()) for row in table.rows] == lines * repeat
    assert table.guessed_encoding == (encoding if encoding.startswith("cp") else None)


def test_quoted_cells_keep_delimiters_and_line_breaks() -> None:
    table = read('Name,Note\n"Diaz, Ana","one\ntwo ""three"""\nBo,x\n')
    assert table.rows[0] == {"Name": "Diaz, Ana", "Note": 'one\ntwo "three"'}
    assert table.row_numbers == [2, 3]


def test_an_open_quote_is_refused_and_does_not_swallow_rows() -> None:
    assert refused('Name,Note\nAna,"open\nBo,x\nCy,y\n') == "unreadable_file"


def test_one_column() -> None:
    assert read("Email\na@example.com\nb@example.com\n").headers == ["Email"]


def test_title_rows_are_skipped_and_counted() -> None:
    table = read("Attendees 2025,,\n,,\nEmail,Name,City\na@example.com,Ana,Pune\n")
    assert (table.headers, table.skipped_rows) == (["Email", "Name", "City"], 2)
    assert table.row_numbers == [4]


def test_a_blank_header_does_not_turn_the_first_contact_into_the_header() -> None:
    table = read("Email,,City\na@example.com,Ana,Pune\nb@example.com,Bo,Oslo\n")
    assert table.headers == ["Email", "column_2", "City"]
    assert len(table.rows) == 2


def test_cells_beyond_the_header_are_kept() -> None:
    table = read("Email,Name\na@example.com,Ana,extra\nb@example.com\n")
    assert table.headers == ["Email", "Name", "column_3"]
    assert table.rows[0]["column_3"] == "extra"
    assert table.rows[1] == {"Email": "b@example.com", "Name": "", "column_3": ""}


def test_header_names() -> None:
    assert name_headers(["Email", "", "email", "Email", " First\nname "]) == [
        "Email", "column_2", "email_2", "Email_3", "First name",
    ]  # fmt: skip
    assert name_headers(["a", "a", "a_2"]) == ["a", "a_3", "a_2"]


@given(st.lists(st.sampled_from(["a", "A", "a_2", "", "column_1", "b"]), min_size=1, max_size=9))
def test_header_names_are_always_unique(cells: list[str]) -> None:
    names = [name.lower() for name in name_headers(cells)]
    assert len(set(names)) == len(cells)


def test_xlsx_types_become_text() -> None:
    table = read(
        xlsx(
            ["Email", "Joined", "Seen", "Value", "Phone", "Ok"],
            [
                "a@example.com",
                date(2025, 3, 4),
                datetime(2025, 3, 4, 9, 30),
                1200.0,
                2025550123,
                True,
            ],
            ["b@example.com", None, None, 12.5, None, None],
        )
    )
    assert table.kind == "xlsx"
    assert list(table.rows[0].values()) == [
        "a@example.com", "2025-03-04", "2025-03-04 09:30:00", "1200", "2025550123", "true",
    ]  # fmt: skip
    assert table.rows[1]["Value"] == "12.5"


def test_cell_text_for_rare_types() -> None:
    assert cell_text(None) == ""
    assert cell_text(time(9, 30)) == "09:30:00"
    assert cell_text(1e20) == "1e+20"


def test_a_renamed_file_is_judged_by_its_content() -> None:
    assert refused(b"%PDF-1.7 ...") == "unsupported_file"
    assert refused(b"\xd0\xcf\x11\xe0old excel") == "unsupported_file"
    assert refused(b"Email,Name\x00\x01") == "unsupported_file"
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("word/document.xml", "x")
    assert refused(archive.getvalue()) == "unsupported_file"
    assert refused(b"PK\x03\x04 not really a zip") == "unreadable_file"


def test_a_workbook_without_sheet_data_is_unreadable() -> None:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("xl/workbook.xml", "<nonsense")
    assert refused(archive.getvalue()) == "unreadable_file"


@pytest.mark.parametrize("data", ["", "  \n ", ",,\n,,", "Email,Name\n", "Email,Name\n , \n"])
def test_empty_files(data: str) -> None:
    assert refused(data) == "empty_file"


class TestLimits:
    def test_size(self) -> None:
        exact = Limits(max_bytes=20, max_rows=10, max_columns=10)
        assert len(read("Email\na@example.com\n", exact).rows) == 1
        assert refused("Email\naa@example.com\n", exact) == "file_too_large"

    def test_rows(self) -> None:
        lines = [f"p{i}@example.com,P" for i in range(5000)]
        assert len(read("\n".join(["Email,Name", *lines])).rows) == 5000
        assert refused("\n".join(["Email,Name", *lines, "x@example.com,X"])) == "too_many_rows"

    def test_columns(self) -> None:
        def wide(count: int) -> str:
            cells = [f"v{i}" for i in range(count)]
            return ",".join(f"h{i}" for i in range(count)) + "\n" + ",".join(cells)

        assert len(read(wide(60)).headers) == 60
        assert refused(wide(61)) == "too_many_columns"

    @pytest.mark.parametrize(
        ("cell", "code"),
        [("XFD5000", "too_many_columns"), ("XFD1048576", "too_many_columns"),
         ("B1048576", "too_many_rows")],
    )  # fmt: skip
    def test_one_cell_very_far_away(self, cell: str, code: str) -> None:
        """The reader would need gigabytes for the empty space, from a file of 5 KB."""
        assert refused(far_away(cell, "x")) == code

    def test_the_place_of_a_cell_can_be_left_out_of_the_file(self) -> None:
        def without_places(xml: str) -> str:
            xml = re.sub(r'<c r="[A-Z]+[0-9]+"', "<c", xml)
            return xml.replace('<row r="3"', '<row r="900000"')

        data = changed(xlsx(["Email", "Name"], ["a@example.com", "A"], ["b", "B"]), without_places)
        assert refused(data) == "too_many_rows"

    def test_empty_cells_far_away_do_no_harm(self) -> None:
        # Formatting whole columns leaves such cells in ordinary files
        table = read(far_away("Z1048576", None))
        assert [len(table.rows), table.headers] == [1, ["Email", "Name"]]

    def test_a_small_xlsx_that_unpacks_to_a_huge_one(self) -> None:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", "x")
            z.writestr("xl/worksheets/sheet1.xml", b"0" * (50 * 1024 * 1024 + 1))
        assert len(archive.getvalue()) < 100_000
        assert refused(archive.getvalue()) == "file_too_large"


@given(st.binary(max_size=300))
def test_random_bytes_are_read_or_refused(data: bytes) -> None:
    try:
        read(data)
    except ReadError:
        pass
