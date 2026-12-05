"""Claims in the documentation that can go stale."""

import re
from pathlib import Path

import hakiki

ROOT = Path(__file__).resolve().parent.parent


def test_readme_line_count_is_the_real_count():
    """The README quotes `wc -l src/hakiki/*.py`. Update it when the code changes.

    The count is taken from the package being tested, so it also works when the
    tests run against an installed wheel with no src/ directory.
    """
    package = Path(hakiki.__file__).parent
    real = sum(p.read_bytes().count(b"\n") for p in package.glob("*.py"))
    assert real > 0
    stated = re.search(r"The package is ([\d,]+) lines", (ROOT / "README.md").read_text(encoding="utf-8"))
    assert stated, "the README no longer states the line count"
    assert int(stated.group(1).replace(",", "")) == real


def test_changelog_has_the_current_version():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{hakiki.__version__}]" in changelog
    link = f"https://github.com/ignotia22/hakiki/releases/tag/v{hakiki.__version__}"
    assert f"[{hakiki.__version__}]: {link}" in changelog
