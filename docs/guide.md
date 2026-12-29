# Using oddline

oddline answers two questions: **what is different** between some logs or config files, and **which of these differences
do I want** in my file. This guide shows both with real screens. The logs are recordings of a virtual
machine, before and after it got twice as much memory; the config file is the one of an SSH server.

- [In one minute](#in-one-minute)
- [Comparing two files](#comparing-two-files)
- [What is special about this boot?](#what-is-special-about-this-boot)
- [Merging a config file](#merging-a-config-file)
- [The window](#the-window)
- [Your own log format](#your-own-log-format)
- [When lines could belong together in several ways](#when-lines-could-belong-together-in-several-ways)
- [In scripts](#in-scripts)
- [With Git](#with-git)
- [All keys](#all-keys)
- [If something looks odd](#if-something-looks-odd)

How to install oddline is described in the [README](../README.md#installation).

## In one minute

| I want to | Command |
|---|---|
| compare two logs | `oddline before.log after.log` |
| compare this boot with the last one | `oddline <(journalctl -k -b -1) <(journalctl -k -b 0)` |
| compare a file on two servers | `oddline <(ssh web1 cat /etc/ssh/sshd_config) <(ssh web2 cat /etc/ssh/sshd_config)` |
| find what is special about one of several logs | `oddline monday.log tuesday.log wednesday.log` |
| take over what a package update brought | `sudo "$(command -v oddline)" merge /etc/ssh/sshd_config` |
| do the same in a window | `oddline gui before.log after.log` |

To keep a kernel log for later, write it to a file: `dmesg > before.log`, if necessary as root.

In the terminal `?` shows all keys and `q` quits. Only merging, with `oddline merge` or `oddline gui --merge`, ever changes a
file, and only after you have confirmed it.

## Comparing two files

```
oddline before.log after.log
```

![Two kernel logs next to each other](screenshots/terminal-compare.png)

- The symbol between the columns says how the right line compares with the left one.
- Reversed text is what has changed inside a line. Dim text, here the timestamps, is ignored in the comparison.
- `»` means that the line goes on, `«` that its start is hidden. If the sign is reversed, there is a change in the part that
  you cannot see. The two lines `L` and `R` show the current row in the full width of the
  terminal, and `Enter` shows all of it.
- The bar below counts everything and names the profile, which decides what is ignored.

| Symbol | Meaning |
|---|---|
| (none) | equal |
| `~` | masked: differs only in what the profile ignores |
| `≠` | changed |
| `↕` | moved: the same line at another place |
| `↕≠` | moved and changed |
| `+` | added: only on the right |
| `-` | removed: only on the left |

### Leaving only what matters

Of the 338 rows most are equal or differ only in their timestamps. Press `U` to hide the unchanged lines, `M` to hide the
masked ones and `I` to hide the ignored text at the start of each line. `n` and `p` go from difference to difference:

![Only the changed lines are left](screenshots/terminal-changes.png)

Apart from zeros the addresses begin with `7f` instead of `3f`: the machine has 2 GB of memory instead of 1 GB. Nothing disappears silently, the
place of hidden lines always says how many there are.

On a line that only moved `m` jumps to its other place, and `v` goes to the next one.

### Are both logs actually the same?

Some lines come in another order at every boot. Press `U`, `M` and `V`, which also hides lines that only moved. If
nothing but hidden lines is left, both files have the same content apart from the order and what the profile ignores:

![Two boots without a real difference](screenshots/terminal-same.png)

The counters say the same: `≠`, `↕≠`, `+` and `-` are 0, and `↕` says how many lines moved. For the same question in a
script see [below](#in-scripts). With more than two files `U`, `M` and `V` hide only what is equal, masked or moved in all of
them, while the counters are those of the file on the right.

### What was ignored?

`i` lists every rule of the profile and how many lines it has affected:

![Every rule with a counter](screenshots/terminal-ignored.png)

oddline chooses the profile `dmesg` or `journal` if it fits at least 90 % of the lines of every file, and otherwise
`none`, which ignores nothing. `--profile none` switches it off if you want to see every byte.

## What is special about this boot?

Two boots of the same machine are never quite equal, so a single comparison shows too much. Give oddline some normal
logs and the odd one, up to nine in all:

```
oddline boot-1.log boot-2.log boot-3.log boot-4.log
```

Press `4` to see the fourth file on the right, then `O` for lines that no other file has. `I` makes room by hiding
the timestamps:

![Only the lines that are special in the fourth boot](screenshots/terminal-one-boot.png)

The bar in the middle has one symbol per file. `R` is the reference on the left, with which all others are compared, `=`
is equal, and `⇅` stands for moved and changed. So `R==≠` reads: boots 1 to 3 agree, boot 4 is different.

`D` shows the places where all other files agree and only this one differs or lacks the line. `r`, or
`--reference FILE` at the start, makes another file the reference.

## Merging a config file

After an update your own `sshd_config` is still in use, and the new one of the package lies next to it. Without a second name
oddline finds `sshd_config.dpkg-dist` or `sshd_config.ucf-dist` by itself and asks whether to use it:

```
sudo "$(command -v oddline)" merge /etc/ssh/sshd_config
```

The left file is the **target**, the only one that is changed. The right one is the **source**. You decide about each group of
lines, and the sign next to it shows how: `?` undecided, `t` taken, `k` kept.

| Key | |
|---|---|
| `t` | take the lines of the source |
| `k` | keep the lines of the target |
| `o` | undecided again |
| `u` | go to the next undecided group |
| `K` | keep all groups that are still undecided |
| `T` | take **all** groups, also those that are kept, so your own changes are lost |
| `z` / `y` | undo / redo any of these |
| `P` | preview: the target compared with the result, `P` again goes back |
| `w` | save, after a summary |

### Let a base decide the easy part

If oddline knows the version that both files come from, the **base**, it sees who has changed what. It looks for this version in the
caches of ucf and APT and asks whether to use it. You can also name it:

```
oddline merge --base sshd_config.old sshd_config sshd_config.dpkg-dist
```

![A conflict in a merge with a base](screenshots/terminal-merge.png)

Everything that only one side has changed is decided already and marked with an asterisk: `k*` is one of your changes and will
be kept, `t*` one of the package and will be taken. Here this leaves 2 of 13 groups, and `u` goes from one to the next.
You have switched off passwords, and the package has changed the comment above that line. Both belong to one group, so
oddline does not guess: it stays `?`, and the status says `CONFLICT`.

The column `BTS` compares target and source with the base, which is `R`: `R≠=` means that only the target has changed
the line, `R=≠` only the source. `B`, `T` and `S` at the bottom are the current line in all three files.

### Saving

`w` shows what is going to happen, and `Enter` does it:

![Summary before saving](screenshots/terminal-save.png)

- Groups that are still undecided stay as they are in the target. The summary says at which lines they are.
- The target keeps its owner, mode, access control lists and attributes. If that is not possible, it is not changed.
- If somebody else has changed the target in the meantime, oddline says so and does not write.
- There is no backup copy of the old version. If you want one, copy the file before.
- After saving oddline stays open. Groups that you have kept stay kept, and `q` quits.

Whether the result makes sense for the program is something only the program knows. The safe way is to press `a`
instead of `Enter`, which writes a new file, to check that one, for SSH with `sshd -t -f NEWFILE`, and only then to
save the target itself.

## The window

```
oddline gui before.log after.log
oddline gui --merge --base sshd_config.old sshd_config sshd_config.dpkg-dist
```

This comparison is one with another virtual machine type, so many lines are new:

![Two logs in the window](screenshots/compare-light.png)

The window has the same symbols as the terminal and nearly the same keys, `F1` lists them. `Ctrl+W` closes it, `Shift+E` and
`e` open the left and the right file in your text editor, and `F5` compares again after you have saved there. You can also start it without files, drop some
onto it, or choose two or more in the file manager and "Open With" (after `oddline gui --install`).

![A merge in the window](screenshots/merge-light.png)

When merging, the buttons at the bottom do what the keys do. The window asks before unsaved decisions are lost.

It does not run as root. If you may not write to the target, it says so before the first decision and shows
the command for the terminal. The colors follow the light or dark style of your desktop:

![The same merge in the dark style](screenshots/merge-dark.png)

## Your own log format

For a program with its own timestamps write a profile. Create the directory with `mkdir -p ~/.config/oddline/profiles`
and save this there as `app.toml`:

```toml
name = "app"

# Removed from the start of a line
[[prefix]]
id = "app-timestamp"
pattern = '^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d '

# Replaced by a placeholder wherever it occurs. Only the part named "hide" is replaced.
[[mask]]
id = "session"
pattern = 'session (?P<hide>\d+) opened'
replace = "<N>"
```

Then compare as usual:

```
oddline app-1.log app-2.log
```

![Timestamps and session numbers are ignored](screenshots/terminal-profile.png)

Times and session numbers are dim now, and only the new version is left as a difference. oddline chooses the
profile by itself, because its prefix fits; `--profile app` demands it. Check with `i` that no rule hides more than it should.

## When lines could belong together in several ways

In config files with many equal lines, such as `}`, there is often more than one way to put them next to each
other. For small files oddline can search for the best of all possible ways, here for the three best ones:

```
oddline --rank 3 nginx-1 nginx-2
```

![The best alignment, with ambiguous lines](screenshots/terminal-ranking.png)

`proven optimal` says that no other alignment is better. `?` marks lines that could just as well belong to others: the new
section could also begin one or two lines earlier. `+` and `-` show the next and previous alignment. If you are comparing already,
`B` searches for the single best one. After 60 seconds or 1 GB of memory
the search stops and says how good the best one so far is at least, for example `at least 97 % of optimum`.

## In scripts

`oddline diff --json` prints the comparison. The exit status is 0 without a difference, 1 with one and 2 after an
error. Lines that differ only in what the profile ignores do not count as a difference, but lines that moved do.

```sh
# How many lines are equal, masked, changed ...?
oddline diff --json before.log after.log | jq -r '.entries[].status[1]' | sort | uniq -c

# All lines that are new or changed
oddline diff --json before.log after.log |
    jq -j '.entries[] | select(.status[1] | IN("added", "changed", "moved_changed")) | .lines[1].text'

# Are both the same, even if some lines have moved?
oddline diff --json before.log after.log |
    jq -e 'all(.entries[].status[1]; IN("equal", "masked", "moved"))' > /dev/null && echo same
```

Lines that are not valid UTF-8 have `base64` instead of `text`, and the second command prints `null` for them.

## With Git

`git difftool -y -x oddline` shows the changes in a repository without any setup. To use oddline for conflicts too, add this
to `~/.gitconfig`:

```ini
[diff]
    tool = oddline
[difftool]
    prompt = false
[difftool "oddline"]
    cmd = oddline \"$LOCAL\" \"$REMOTE\"
[merge]
    tool = oddline
[mergetool "oddline"]
    cmd = "cp \"$LOCAL\" \"$LOCAL.old\"; oddline merge --base \"$BASE\" \"$LOCAL\" \"$REMOTE\"; cmp -s \"$LOCAL\" \"$LOCAL.old\" || cp \"$LOCAL\" \"$MERGED\"; rm \"$LOCAL.old\""
```

Then `git difftool` compares and `git mergetool` goes through the conflicts, with your version on the left.

- Decide every group before you save. Git takes the file as resolved after saving, and groups that are still
  undecided stay as in your version.
- If Git asks "Was the merge successful?", answer `n`. It asks if you quit without saving, or if the result is exactly your
  version. The file still has the conflict markers then. To keep your version use `git checkout --ours FILE` and `git add FILE`.

## All keys

| Key | Comparing and merging |
|---|---|
| `n` / `p` | next / previous group of differences |
| `/`, then `f` / `F` | search in all lines, next / previous match |
| `Enter` | complete lines of this row |
| `Left` / `Right` | scroll the text sideways |
| `U` `M` `V` | hide unchanged, masked, moved lines |
| `I` | hide ignored text at the start of each line |
| `v` / `m` | next moved line / other place of this line |
| `i` | profile, counters and limits of the search |
| `Tab`, then `e` | choose a file and open it in `$EDITOR`, then compare again |
| `?` / `q` | help / quit |

In a merge nothing is ignored and no line counts as moved, so `M`, `V`, `I`, `v` and `m` have no effect there. `e` opens
only the target, and only while there are no unsaved decisions.

| Key | Three to nine files |
|---|---|
| `1` to `9` | show this file on the right |
| `r` | exchange both files, the right one becomes the reference |
| `O` | only lines that no other file has |
| `D` | only places where all others agree and this file differs |

| Key | Best alignment |
|---|---|
| `B` | start or stop the search |
| `+` / `-` | next / previous alignment, after a start with `--rank K` |

The keys for decisions are [above](#merging-a-config-file).

## If something looks odd

| You see | It means |
|---|---|
| `␛`, `␍`, `→`, `<FF>`, `<U+202E>` in another color | characters that cannot be shown: escape, carriage return, tab, a byte that is not UTF-8, an invisible character. They never reach your terminal |
| `<no newline>` | the last line of the file does not end with a line break |
| `lines with limited search` | there were too many similar lines to compare each with each. The lines are all there, but some could be shown as added and removed instead of changed |
| `NOT UP TO DATE` | a file could not be read again, the screen shows the state before |
| `NOT SAVED` | the reason follows, and the target has not been written |
| `binary file` | the file contains a NUL byte; only text can be compared |
| a line that moved is shown as removed and added | in a merge this is on purpose, because each place needs a decision of its own. In a comparison it happens to lines with fewer than 4 visible characters, such as `}` |
