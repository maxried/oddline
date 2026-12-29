# oddline

Compare kernel logs and config files line by line without losing the original lines, and merge
config files block by block, in the terminal or in a window for GNOME. The [guide](docs/guide.md) shows
with pictures how to use it. Why it is the way it is
is written in `docs/decisions.md`.

**Early version.** The main author is Claude, an AI model by Anthropic: it wrote nearly all code, tests and documents.
maxried gave the assignment, made the decisions about it and maintains the project. There are many tests, but the window has hardly been used on a real desktop so far. Keep a copy
of important files before you merge into them.

![Two kernel logs in the window](docs/screenshots/compare-light.png)

## Comparing in the terminal

```
oddline before.log after.log
oddline <(ssh vm dmesg) old.log
oddline diff --json before.log after.log
```

Each line has a symbol: `~` differs only in what the profile ignores, `↕` moved, `≠` changed, `↕≠` moved and
changed, `+` added, `-` removed. `n` and `p` go from difference to difference, `U`, `M` and `V` hide
unchanged, ignored and moved lines, `Enter` shows complete lines, `e` opens `$EDITOR`, `?` explains
everything else. Control characters and invisible characters are spelled out.

Up to nine files can be compared. The first one, or the one given with `--reference FILE`, is the reference
and stays on the left; the digits choose the file on the right, and a bar in the middle shows one symbol
per file. To find out what is special about one boot, compare it with some normal ones, choose it with
its digit and press `O` (lines that no other file has) or `D` (all others are the same there):

```
oddline monday.log tuesday.log wednesday.log thursday.log
```

For small files `--optimal`, or the key `B`, searches for the best of all possible alignments of the lines
and says how certain it is: `proven optimal` or `at least 97 % of optimum`. A `?` between the columns
marks lines that could belong to others just as well, which matters if a finding depends on them.
`--rank 5` finds the five best alignments, `+` and `-` switch between them. The search stops after 60
seconds or 1 GB of memory, see `--time-limit` and `--memory-limit`, and then shows the best one so far.

`oddline diff --json` exits with 0 if there is no difference, 1 if there is one, 2 after an error.

## Merging

`oddline merge TARGET SOURCE` shows the differences and asks for each group of lines: `t` takes it from
the source, `k` keeps the target, `P` shows a preview, `w` saves. Without SOURCE it proposes
`TARGET.dpkg-dist` or `TARGET.ucf-dist`. The source is never changed. The target keeps its owner, mode,
access control lists and attributes, or it is not changed at all.

With `--base BASE`, the version that both files come from, everything that only one side has changed is
decided in advance, and only conflicts are left. Without it oddline looks for the version that the
package delivered in the caches of ucf and APT and asks whether to use it.

## The window

`oddline gui [FILE ...]` compares, `oddline gui --merge TARGET SOURCE` merges in a window for GNOME, with the same
features and keys as in the terminal; `F1` shows them. Files can also be opened with a dialog or dropped
onto the window. The window does not run as root: for files in `/etc` it shows the command for the terminal.

## Installation

The terminal version needs Python 3.11 or later and nothing else:

```
uv tool install https://github.com/maxried/oddline/releases/download/v0.1.0/oddline-0.1.0-py3-none-any.whl
```

In a copy of this repository `uv tool install .` does the same.

For the window also install GTK 4, libadwaita 1.7 or later and PyGObject from your distribution (Fedora:
`python3-gobject gtk4 libadwaita`, Debian: `python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`), and let oddline see them:

```
pipx install --system-site-packages --python /usr/bin/python3 .
oddline gui --install
```

The second command adds oddline to your applications and to "Open With" for text files.

Both install into `~/.local/bin`, where `sudo` does not look. As root, name the program with its path:

```
sudo "$(command -v oddline)" merge /etc/ssh/sshd_config
```

## Profiles

A profile says what is ignored when lines are compared. The original lines are always shown. `none`,
`dmesg` and `journal` are built in; without `--profile` the one is chosen whose prefix fits at least
90 % of the lines of every file. Own profiles are TOML files in `~/.config/oddline/profiles/`:

```toml
name = "app"

# Removed from the start of a line
[[prefix]]
id = "app-timestamp"
pattern = '^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d '

# Replaced by a placeholder wherever it occurs. If the pattern has a group named "hide", only this
# part is replaced and the rest only describes where it is.
[[mask]]
id = "session"
pattern = 'session (?P<hide>\d+) opened'
replace = "<N>"

# Optional: lines from this similarity on can belong together, and lines with fewer visible
# characters never count as moved.
[match]
similarity = 0.80
min_chars = 4
```

Every rule counts the pairs of lines in which the text it hides differs.

Development needs only Podman: `./dev check` runs every check in a container.

License: GPL-3.0-or-later. Test data in `corpus/public/` has its own licenses, see
`corpus/README.md`.
