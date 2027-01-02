"""The image build refuses a VERSION that isn't X.Y.Z or has no changelog section; catch that before merging."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_version_is_releasable():
    version = (ROOT / "VERSION").read_text().strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"VERSION must be X.Y.Z, not {version!r}"
    assert f"\n## {version} " in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
