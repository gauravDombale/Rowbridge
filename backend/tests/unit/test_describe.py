"""Every error code that the code can give has words."""

import re

from rowbridge.core.describe import ERRORS
from rowbridge.settings import ROOT


def test_every_error_code_has_words() -> None:
    source = "".join(p.read_text() for p in (ROOT / "backend" / "rowbridge").rglob("*.py"))
    calls = re.findall(r"\bfail\((.+?)\)", source)
    codes = {code for call in calls for code in re.findall(r'"([a-z_]+)"', call)}
    assert len(codes) > 15
    assert codes | {"required"} == set(ERRORS)
