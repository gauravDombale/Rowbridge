"""How visitors' addresses are counted for the daily limit."""

import pytest

from rowbridge.api.imports import _network


@pytest.mark.parametrize(
    ("address", "counted_as"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::1", "2001:db8:1:2::/64"),
        ("testclient", "testclient"),
    ],
)
def test_a_block_of_ipv6_addresses_counts_as_one_visitor(address: str, counted_as: str) -> None:
    assert _network(address) == counted_as
