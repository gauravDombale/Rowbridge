"""The demo files in the repository are exactly what their script makes."""

from rowbridge.settings import SAMPLES
from scripts.make_samples import files


def test_making_the_samples_again_changes_nothing() -> None:
    kept = {
        path.relative_to(SAMPLES).as_posix(): path.read_bytes()
        for path in SAMPLES.rglob("*")
        if path.is_file()
    }
    assert files() == kept
