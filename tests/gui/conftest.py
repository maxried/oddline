"""Settings for the tests of the window."""

import sys
from collections.abc import Iterator
from types import TracebackType

import pytest


@pytest.fixture(autouse=True)
def no_hidden_errors(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """GTK goes on after an error in one of our functions, and then the test has to fail."""
    errors: list[BaseException] = []

    def remember(_: type[BaseException], error: BaseException, __: TracebackType | None) -> None:
        errors.append(error)

    monkeypatch.setattr(sys, "excepthook", remember)
    yield
    assert not errors, errors
