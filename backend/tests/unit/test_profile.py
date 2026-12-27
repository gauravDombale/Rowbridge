import pytest

from rowbridge.core.profile import find_date_order, profile_column, profile_table, varied_samples


@pytest.mark.parametrize(
    ("values", "order"),
    [
        (["13/04/2025", "03/04/2025"], "day_first"),
        (["03/04/2025", "04/13/2025"], "month_first"),
        (["03/04/2025", "05/06/25"], "ambiguous"),
        (["13/04/2025", "04/13/2025"], "ambiguous"),
        (["05/05/2025"], None),
        (["03/04/2025 10:30"], "ambiguous"),
        (["2025-03-04", "4 March 2025"], None),
        (["99/99/2025", "hello"], None),
        ([], None),
    ],
)
def test_date_order(values: list[str], order: str | None) -> None:
    assert find_date_order(values) == order


def test_shares_ignore_blank_cells() -> None:
    column = profile_column("Mail", 1, ["a@example.com", "n/a", "", "broken"])
    assert (column.blank_share, column.distinct_count, column.email_share) == (0.5, 2, 0.5)
    assert column.distinct_values == ["a@example.com", "broken"]


def test_known_kinds_are_recognised() -> None:
    dates = profile_column("d", 1, ["03/04/2025", "2025-03-04"])
    assert dates.date_shares == {"%Y-%m-%d": 0.5, "%d/%m/%Y": 0.5, "%m/%d/%Y": 0.5}
    assert dates.phone_share == 0
    assert profile_column("p", 1, ["+1 202 555 0123", "020 7946 0123"]).phone_share == 1
    money = profile_column("m", 1, ["$1,200.00", "€50", "EUR 7", "20"])
    assert money.number_share == 1
    assert money.currency_signs == ["$", "€"]


def test_long_and_many_values_are_cut() -> None:
    column = profile_column("x", 1, [f"{i} " + "y" * 200 for i in range(60)])
    assert column.distinct_values is None
    assert len(column.samples) == 12
    assert max(map(len, column.samples)) == 80


def test_samples_show_different_shapes_first() -> None:
    values = [*(f"202-555-01{i:02}" for i in range(20)), "+44 20 7946 0123", "unknown"]
    assert {"+44 20 7946 0123", "unknown"} <= set(varied_samples(values, limit=3))


def test_empty_column() -> None:
    profile = profile_table(["a"], [{"a": ""}])
    assert profile.column("a").blank_share == 1
    assert profile.names == ["a"]
