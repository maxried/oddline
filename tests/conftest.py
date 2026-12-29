"""Settings for all tests."""

from hypothesis import settings

# The time of one example says nothing on a busy computer; tests/test_timing.py measures times.
settings.register_profile("oddline", deadline=None)
settings.load_profile("oddline")
