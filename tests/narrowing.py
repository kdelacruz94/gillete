"""What a test takes for granted, checked when it runs and known to the type checker."""

from typing import TypeVar

Value = TypeVar('Value')


def present(value: Value | None) -> Value:
    """The value, where None would mean that the test looks at the wrong thing."""
    assert value is not None, 'Nothing is there'
    return value
