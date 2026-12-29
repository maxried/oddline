# Every recipe runs inside the container: ./dev <recipe>

# Everything that has to pass. Timing tests run alone afterwards so that load does not distort them.
check: static timing

[parallel]
static: format-check lint types test gui

format-check:
    ruff format --check .

lint:
    ruff check .

types:
    mypy

test *args:
    pytest -n auto --dist worksteal -m "not timing" --ignore=tests/gui {{ args }}

# A short selection for GitHub. Run ./dev check before a release, which takes much longer.
[parallel]
quick: format-check lint types quick-tests quick-gui

quick-tests:
    pytest -n 2 --dist worksteal -m "not timing" tests/test_architecture.py tests/test_base.py \
        tests/test_diff.py tests/test_guide.py tests/test_profiles.py tests/test_save.py \
        tests/test_session.py tests/test_tui_many.py tests/test_tui_merge.py

quick-gui:
    tests/gui/environment.sh pytest -n 2 --dist worksteal tests/gui/test_dialogs.py tests/gui/test_keys.py

# The window, with the Python and GTK of the system on a display that nobody sees.
gui *args:
    tests/gui/environment.sh pytest -n 4 --dist worksteal tests/gui {{ args }}

# Write pictures of the window and the terminal to docs/screenshots.
screenshots:
    mkdir -p docs/screenshots
    tests/gui/environment.sh python -m tests.gui.screenshots | tar -x --no-same-owner -C docs/screenshots

timing:
    pytest -m timing --ignore=tests/gui || test $? -eq 5

# Print precision and recall of similar lines and how much is left to read.
quality:
    python -m tests.quality

# Rewrite files to the project style.
format:
    ruff format .
    ruff check --fix .

# Write the generated test cases to corpus/generated.
corpus *seed:
    python -m corpus.tools.generate {{ seed }}
