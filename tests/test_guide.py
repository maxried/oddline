"""The documents for users must not promise what does not exist."""

import re
from pathlib import Path

import pytest

from oddline.engine.profiles import parse_profile

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize("name", ["README.md", "docs/guide.md"])
def test_links_lead_to_something(name: str) -> None:
    text = (ROOT / name).read_text("utf-8")
    links = re.findall(r"\]\(([^)]+)\)", text)
    assert links
    for link in links:
        path, _, heading = link.partition("#")
        target = (ROOT / name).parent / path if path else ROOT / name
        assert target.is_file(), link
        if heading:
            headings = re.findall(r"^#+ (.+)$", target.read_text("utf-8"), re.MULTILINE)
            found = {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in headings}
            assert heading in found, link


@pytest.mark.parametrize("name", ["README.md", "docs/guide.md"])
def test_example_of_a_profile_is_valid(name: str) -> None:
    [example] = re.findall(r"```toml\n(.*?)```", (ROOT / name).read_text("utf-8"), re.DOTALL)
    assert parse_profile(example, "app.toml").name == "app"
