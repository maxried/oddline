# Decisions

Each entry: decision, alternative, reason. "Brief" is the assignment this project
implements. It is not part of this repository; "the user" is its author, and the steps are its parts.

## Contradictions and gaps in the brief

| Topic | Decision | Alternative and reason |
|---|---|---|
| Name | `oddline`: command, package, `~/.config/oddline/profiles/` | The working title `admin-meld`. Chosen by the user |
| `make check` | `./dev check`, which runs `just check` in a Podman container | `make`. The user asked for modern tools and an unchanged host |
| Changing the reference file | The comparison is computed again, same as `--reference` | Reusing the entries. The display would then depend on which file was the reference first |
| Similar lines that cross within one gap | The best chain without crossings is `changed`, the rest `moved_changed` | Calling all of them `changed`. Crossing lines cannot stand next to each other |
| Lines below `min_chars` | Never moved, so they become `added`/`removed` | The criterion "a shuffled file has no `added`" therefore applies to longer lines |
| Line endings | Part of the comparison key: CRLF versus LF is `changed`, not `masked` | Ignoring them. `masked` counts as equal for the exit code and would hide a real difference |
| Merge blocks in JSON and equal lines of the entries | Both use the same choice among equal lines (`anchors.py`), so without a profile they always agree | The blocks as `rapidfuzz` returns them. Then the JSON would cut a merge differently from the merge view |
| Merge blocks in JSON for more than two files | Only for two files | Blocks are defined for a merge, and there is none for more files |
| `proven optimal` when the upper bound is reached | Refers to the value. If ranking or ambiguity is unchecked, the display says so | Claiming more than was proven |
| "Contiguous blocks" in the ranking | Per file pair the number of runs of directly consecutive matches, summed | Counting columns. That would depend on the order of gaps |
| Files named `diff` or `merge` | Write `./diff` | Guessing. The first word is always the subcommand |
| Standard input in the TUI | Keys are read from `/dev/tty`; the editor is disabled for that file | Rejecting `-` in the TUI |
| `.deb` files with zstd before Python 3.14 | Skipped with a visible message | Another dependency for a rare case |
| GTK "from 4.10" | libadwaita 1.7, see "The window" | `Adw.MessageDialog`, deprecated |

## Reference data and measurement

**Similarity** is the normalized Indel similarity of the comparison keys,
`1 - (insertions + deletions) / (length a + length b)`. This is the ratio of `difflib`, computed
exactly, and what `rapidfuzz` offers. The brief sets the threshold 0.80 but not the measure.

**Similar pairs in real logs.** The annotators paired 157 lines by meaning, without knowing the
threshold. 18 of the pairs are equal after masking and are left out, because there is nothing to find.
The other 139 are all counted, also the 3 below the threshold of 0.80, which cannot be found. Step 1
had planned to leave out 9 pairs below 0.80; with the masks this is not necessary.

**Both annotators are the same language model** with separate contexts. Their full agreement is weaker
evidence than that of two people. A spot check of the pairs by meaning found no error.

**Strict and tolerant precision.** With many near-identical lines a different partner can be just as
similar as the reference. Both numbers are reported; the strict one decides about the criterion.

**Generated cases are not committed.** Seed plus manifest prove the same bytes. Alternative: 10 MB in
1389 files.

**The recorded answers are unambiguous.** A line without an equal counterpart in another version must
not look like a pair with a line that it does not belong to. So a line that is deleted, inserted,
duplicated, or moved and changed resembles none of the other differing lines. Lines that change at
their place may resemble each other, but are clearly closest to their own versions. A moved line
crosses more unchanged lines than there are moved ones. This holds against the base text. Between two
derived versions either of two swapped lines can count as the moved one; the pairs stay the same,
except for lines shorter than `min_chars`, which can then stay without a partner (with other seeds, not
in the files listed in `MANIFEST`). Price: near-identical lines, as in the
templated family, are moved or changed, but not deleted, duplicated, or moved and changed at once. One
convention remains: when a line is duplicated, the first copy is the counterpart. A program that takes
the second one is not wrong, so tests compare such lines by text.

## Tools and dependencies

| Choice | Reason |
|---|---|
| `rapidfuzz` | Exact longest common subsequence and similarity in C++; both would be too slow in Python |
| `just` via `rust-just` | Task runner that is installed and locked with the other development tools |
| `uv`, `uv_build` | One tool for Python versions, locking, building and installing |
| `rich` | Width of characters in terminal cells and styled text; Textual needs it anyway |
| `ruff`, `mypy --strict` | Required by the brief |
| `pytest-xdist` | Runs the tests on all cores |
| Fedora 45 container | GTK, libadwaita and a headless compositor from the same source as the user's desktop |

## Engine

**No own diff algorithm.** `LCSseq.opcodes` gives a longest common subsequence of 2 x 50,000 lines in
0.2 to 0.4 s, also for shuffled, completely different and highly repetitive files. That is fast enough
without trimming common beginnings or dropping one-sided lines, which would need proofs of their own.

**JSON has one entry per line and is pure ASCII.** `grep` and `diff` work on it, and control
characters from a log never reach the terminal.

## Profiles

**What the built-in profiles ignore.** Besides the timestamps and the MHz value from the brief only
values that are measured anew at each boot: the offsets of `kvm-clock` and `sched_clock`, the time
and serial number of audit lines, and in the journal the process ID and the time of the kernel in syslog files. The
alternative was to show them, but then every comparison starts with the same meaningless lines. Each
rule names the text around the value, so that little else can match. The host name is not ignored.
The pattern for MHz values is the one from the brief. It also hides the frequency of the HPET timer,
which depends on the virtual hardware; such a line is shown as masked and counted.
The time to which `rtc_cmos` sets the clock stays visible, although it differs at each boot: a wrong
clock can be a consequence of a change of the hypervisor.

**Known limit of `process-id`.** In syslog files without `kernel:`, "host IOAPIC[0]: " looks exactly
like "host sshd[812]: ", so the number is ignored. The rule counter shows it.

**`hide` group.** Not part of the brief. Python's `re` cannot look back over text of variable length,
which "a number after a host and a program name" needs. Alternative: ignore every number in brackets
followed by a colon. That hid the numbers of CPU features in a test.

**`dmesg --time-format=iso` belongs to the profile `dmesg`.** It has no host name, so the rule for
process IDs must not apply to it. It is told apart by the comma in front of the fraction.

**One broken profile of the user stops `--profile auto`.** Skipping it could silently change what is
ignored. Built-in profiles asked for by name still work. Their names cannot be reused, and if a
profile of the user fits as well as a built-in one, the user's is taken.

**What a counter does not see.** It compares the hidden text, as the brief defines it. If an own rule
hides the same text at another place of the line, the pair is masked although its counter stays 0.

## Moved and similar lines

**Similar lines: the best pair first.** First within each gap between unchanged lines, then in the whole file.
Within a gap only pairs that do not cross are accepted, since they stand side by side as `changed`. The lines of
the others are paired with the rest of the file as `moved_changed`. An earlier version chose the heaviest chain
without crossings directly. That was wrong for lines that changed and also swapped places: several poor pairs in
order outweighed the right ones, and most lines did not get their partner. Now all of them do
(`test_changed_lines_in_another_order_find_their_partner`).

**What makes a pair better.** The threshold applies to the plain similarity, but the best pair is chosen in this
order: number of equal words at the beginning after leading numbers, similarity of the words without a digit, share
of equal words. A fourth rule, the rarity of the common words, was dropped: without it all measured values stayed
the same. The beginning comes first because logs name the device first, and config files the option; states and
values follow. Numbers in front of the first name are values, too: the hour of a cron job or "3 I/O errors on dev
sda1". If any other criterion comes first, "eth0: Link is Up" belongs to "eth1: Link is Up" instead of "eth0: Link
is Down", or a new PCIe port, which moves the address windows of all others on by one, gives half of the lines the
wrong device. Which digits two numbers share says nothing: when the memory of a guest doubles, "Dentry cache ...
131072" has more characters in common with the new "Inode-cache ... 131072" than with the new "Dentry cache ...
262144". In `corpus/public/pcie-ports` now 68 of 73 are right. In the other real logs the rule costs one pair of
139, "resource 9 [mem 0x100000000-...]", which got a new number.

The price of this rule: if a number in front of a name takes the value that belonged to another line, it decides. When three
network cards move from the PCI addresses 03 to 05 to 04 to 06, "e1000 0000:00:04.0 eth1" belongs to "e1000
0000:00:04.0 eth0", and the card without such a counterpart is shown as moved.

**Equally good pairs.** As many as possible stand side by side, then those closest to the corresponding place win.
Among the lines that have moved, those with the same text never cross each other. This replaces three earlier
attempts that offered every line only its nearest partner, or let the plain similarity decide, and that all paired
some repeated lines crosswise.

**A line that was edited in place has not moved.** Files have many equal lines, such as blank lines, `#` or a
message that comes again. `diff` is free to choose which of them belong together. A poor choice put a host opposite
its neighbor if a paragraph was new, or called a line moved that was only edited. So among all choices with the
largest number of equal lines `oddline` prefers the one with the most lines that occur only once, such as the
header of a section, then the one with the most similar lines side by side, and then the one that keeps paragraphs
together (`docs/proofs/anchors.md`). This is exact as long as at most a million pairs of lines are possible between
the unique lines. Above that only lines nearby are considered, and the lines are reported as limited. Lines that
occur once in both files keep their partner. An earlier version exchanged partners among equal lines after the
search. It only helped for lines beside others with the same text, and in rare cases it used a line twice.
Alternative: shift blocks up or down as `git` does. That only helps where nothing stands between the equal lines.
Another earlier version always considered only the eight most similar texts. That failed as soon as more lines were
equally similar.

**Settings that every section has.** `retention_days = 14` in one section looks like the same line in all others.
If each edited line only took a partner by itself, a new section in front gave every other one the setting of its
neighbor. So before that a frame is chosen: as many lines as possible that stay in order with the partner that is
the best one for both, and lines without any doubt, such as the only one that names `web`, count most
(`docs/proofs/similar.md`). In random files with new and deleted sections, in which every line was edited, 66 to 95
% of the lines got the right partner before, and now more than 99.9 %. In the real logs one more pair became right.
If two choices are equally good, the lines in front win, since a setting belongs to the header in front of it.
Before that rule a deleted section gave its values to the edited one in front of it. The price: if the name stands
behind the setting, as `server_name` behind `listen` in nginx or in Apache, and the section in front is new or deleted, the
edited setting is paired with the value of that section. In random files of this kind that happened to about 5 % of the
edited lines; with the header in front to none. What remains: if a section was
deleted and a similar one is new, their lines are paired, since nobody can tell this from an edited one with a new
name.

**Equal lines come first.** The brief wants the equal lines that are left over to be paired before the similar
ones. If `listen 80;` became `listen 81;` in one paragraph and a new paragraph brings its own `listen 80;`, that
one counts as the old line that has moved, and `listen 81;` as added.

**No equal line is given up for a changed one.** If one paragraph is deleted and another one is new right behind an edited
one, the edited line only fits in its place if one blank line less counts as equal. It is then shown as moved and
changed (`test_no_equal_line_is_given_up_for_a_changed_one`). Alternative: count short lines less. Then the
result would no longer have the fewest possible changes, which every other proof relies on.

**Which of two unique lines has moved.** If the lines A, B become B, A, one of them has moved, and both answers
have the same number of equal lines. For lines that occur once in both files `rapidfuzz` decides. If an edited line
stands beside B and B counts as moved, the edited line does so too. In the corpus this concerns one of all pairs,
and only with both files swapped: two lines of `compare-4-templated-049`. Alternative: choose among unique lines as
well. Then they would no longer divide the files into small gaps, and the search would take much longer.

**The place comes before the name.** The brief says to search the gap first and then the whole file. If a
line `nvme 3f2a10: ... 34 C` moved and got a new value, and its old gap contains another device with 34 C,
these two are paired as `changed`, although the same name exists elsewhere. A search over the whole file
at once would find it, but would then also report lines as moved that only changed at their place.
The 5 wrong lines of `corpus/public/pcie-ports` have the same cause.

**Lines without any name.** In "temperature 45 C, fan runs at 1200 rpm" nothing tells a value from a name.
If such lines have new random values, those with a value that occurs on both sides are paired by it,
also if they are then shown as moved.

**Limited search.** The choice among equal lines compares up to 25 million pairs of texts and considers up to a
million pairs of lines. The merge blocks of the JSON are another choice, for the original lines, with the same
limits. They are always correct, and the JSON does not report if this choice was limited; without a profile it is
the same one as for the entries. With 100,000 instead of a million pairs `./dev quality` gives the same values.
Above the limit each line is compared with the 8 nearest ones that have the same text, and with the 4 nearest lines
of each of the 4 most similar texts. In three files with 30 runs of 50 to 150 equal lines, in which lines were
missing on both sides, 38, 116 and 29 lines were shown as moved and changed. With 8 similar texts and lines it was
one line less in the last file, with three times the memory. With only 4 lines of the same text it was 38, 117 and
87, with 16 of each kind 21, 26 and 28, in more than twice the time.

All possible pairs are scored up to 25 million in all gaps together, and the same again in the whole file. Above
that, a line is compared with 128 lines nearby and about as many that share one of its 4 rarest words. Measured
with only this limited search on 6,000 shuffled lines of five kinds, each with one or two changed words: with 2
rare words 87 to 100 % of the lines found their partner, with 4 words 76 to 100 %, with 8 words 75 to 100 %. Four
words are better than two if two words have changed (100 instead of 95 %), and worse if all words come from a list
of 300 (76 instead of 87 %), which is rare in logs. If a line is similar to very many others, only the 16 most
similar ones are ranked after 3 million such pairs. `lines_with_limited_search` in the JSON counts every line for
which not all lines were looked at, also if it has a partner, since a better one may exist. The frame is chosen
among a million pairs of lines in all gaps, and as many in the whole file. Without a frame equal lines can get the
wrong partner, so these are counted, too. Two logs of 50,000 lines each from only six templates take about 40 s,
and nearly all lines are reported. 2,000 different but similar lines that occur 25 times each took 24 s. What no
limit covers is the number of words in similar lines: 1,700 variants of one line with 280 words took 207 s, two
tables of 1,700 lines like `/proc/interrupts` 30 s. The limits of 25 million, 128 and 3 million are chosen for the
running time. With half or twice as much `./dev quality` gives the same values; only the time and how soon a search
is reported as limited change.

Two files of 50,000 lines without anything in common took 8 s with 120 random characters per line, and 15 s with 200 or
600.

**Short lines.** Lines below `min_chars` are never moved, as the brief demands, but they can be
`changed` at their place. The promise that a mixed file has neither `added` nor `removed` therefore only
holds for longer lines.

## Display in the terminal

**A moved line has a row of its own on each side.** The empty place next to it names the line on the
other side with an arrow for the direction, and `m` jumps there and back. The alternative, one row for
both, would tear at least one file out of its order.

**All columns of a row are drawn together.** One widget draws the row of all files at once, so the
columns cannot get out of step, whatever is scrolled or hidden.

**Hidden lines leave a note.** Each run of hidden rows becomes one line with the number of hidden lines
per file. The filter works on rows: a row with several files is only hidden if all its statuses are.

**Two lines above the status bar show the current row in the full width.** In 80 columns a log line gets
about 33. The two lines start shortly before the first change if that would be cut off otherwise. Enter
shows the complete lines, wrapped.

**Everything from a file goes through one function** (`viewmodel/text.py`): control and invisible characters, bytes
that are not UTF-8, and characters whose width differs between terminals appear as stand-ins in another style. So
do all letters that are written from right to left, such as Hebrew and Arabic ones. GNOME terminals reverse
everything between two of them in a row of the screen, also the line number and the border, so the value of one
file stood below the name of the other one. A program can ask such a terminal not to do that, but not through
`tmux`, and others ignore it. These texts are therefore hard to read, but can be searched for as usual. The
characters with different widths include the vowel signs of Indian scripts (category Mc), so Hindi is hard to read.
But if a terminal draws them wider than expected, they push the other file off the screen.
`test_width_of_every_character` compares all 139,140 characters that are drawn as they are with `tmux`, and another
test compares them with the tables of all Unicode versions since 14 (2021). An accent is also spelled out if the
letter exists with it as one character, since `é` can be written in two ways. A `<FF>` in blue italics is a byte,
the same text in the normal style is text. A carriage return and a missing final newline are always shown, a line
feed only as a change.

**Numbers are never cut.** If the status bar does not fit, the names of the statuses go first, then the end of the
name of the profile, then the counters. Something that is left out has the sign ». In the last line a message is
more important than the row of the cursor, which becomes shorter or gives way to it. The number of hidden lines and
the notice about a limited search stay longest, because they say what may be missing on the screen.

**`n` shows every difference.** It scrolls so that as much of a group as possible is visible. If the
group is longer than the screen, it says how many lines follow, and the next `n` goes on there. An
earlier version went straight to the next group, and in a real pair two thirds of the differences never
appeared.

**Invisible characters that Unicode counts as accents or letters** are spelled out as well, from an
explicit list: the default-ignorable code points and the known blank ones.

**The content of a pipe is kept.** `oddline <(ssh vm dmesg) old.log` can only read the first file once. When
the files are compared again after `e`, only regular files are read anew.

**Signals.** SIGTERM and SIGQUIT end the program in the normal way, so that the terminal stays usable, with status
143 or 131. SIGHUP ends the view at once, already while it reads the files, also if the parent ignores it, as
`nohup` does. It comes when the terminal is closed, and leaving in the normal way then waited forever in 4 of 60
cases, because nobody read the last output any more. But the system sends it only to the first process of the
terminal. If that is a script that catches or ignores it, or if there is none, as after `su USER -c`, `oddline` got
no signal and used a whole processor forever. So a thread asks the system whether the terminal is still there; it
sleeps until then and only looks again once per second. Ctrl-C in the editor belongs to the editor.

**A key that is not UTF-8 does nothing.** Textual ended with a traceback, for example if a terminal is set to
Latin-1. Its thread for the input is started again.

**The search looks at the lines as they are shown**, so `<U+202E>` can be typed, and pasted invisible
characters become visible in the field. Only a tab is a single space there, whatever its width is, and
an accent that is spelled out because of its place is found as the accent. A line feed is never part of it.

**Escape characters in pasted text** act as keys, because Textual looks for the end of the paste only. Terminals
such as xterm and VTE replace them before. One that does not would also let the text itself end the paste, with
`ESC [201~`, so no program could be safe in it.

**At most eight accents on a character.** Further ones are spelled out as `<U+0301>`. Otherwise one line with
500,000 accents blocked every key for up to 36 seconds.

**The search covers hidden lines.** A match in a hidden run leads to that run and says so. Leaving
them out would claim that a text does not occur.

**Only known editors get `+N`.** For an unknown `$EDITOR` the line would look like a file name. If the
files cannot be read again afterwards, the old comparison stays and is marked as not up to date.

**Each key takes effect before the next one is looked at.** Textual hands keys from one task to another,
so that keys typed quickly can overtake each other: an `f` after Enter became part of the search text, and
in a merge `k` followed by a search decided about the line that was found. So all keys are bound with
priority, a text field handles Enter and Escape itself, and the program waits for it after every key.

**Dialogs name `q`, not Escape, as the way back.** Both work, but a terminal sends the same byte for Escape
and at the start of other keys. Textual waits 100 ms for the rest, and its input loop looks at this
time only every 100 ms, so Escape alone takes 110 to 130 ms. If another key follows within this time, the
terminal's bytes are the same as for Alt and this key, and the dialog stays open. Shortening this would mean replacing the
input driver of Textual, and over a slow connection an arrow key would be taken for Escape. Only a text
field, where `q` is a letter, has no faster way out.

**Capital letters for filters.** `U`, `M` and `V` hide unchanged, masked and moved lines. Digits would be
shorter, but they choose the file to show when more than two are compared.

**Lowercase letters move, capital letters switch or act on everything**, with `v` for the next moved
line. `I` shows ignored text as short stand-ins to leave more room for the rest of the line.

## Merging and saving

**One view for comparing and merging.** `oddline merge` shows the same table as `oddline`, with the
decision between the columns. A separate result pane would leave too little width; the preview compares
the target with the result instead, which shows exactly what saving will change.

**A merge ignores nothing and knows no moved lines.** If a profile ignored a difference, there would be no
group to decide about, and the result of "take all" would not be the source. A moved line consists of
two groups that are decided alone. If it were shown as moved, taking only the first group would look
harmless and lose the line.

**A proposed source needs a yes.** `.dpkg-dist` and `.ucf-dist` are looked for next to the given name
and next to the file behind a symbolic link. Without a terminal nothing is assumed.

**After saving, the groups that are left stay as they are**, with their decisions, so that nobody has to
reject the same change twice. The files were compared anew at first. But equal lines at the border of a
group can be placed in several ways, and removing other groups sometimes changed the choice: in 35 of 150
random merges of `dovecot` a decision got lost. So `oddline merge` started again with the same files can
divide them a little differently. After editing the files are compared again, and what was kept stays kept if a
group with the same lines is still there. With a base, no other group is preset as taken then: the next
save would write it although nobody has asked. Earlier
decisions cannot be undone, because undo would otherwise pretend to change the saved file back. The
source is not read again, so it may have disappeared in the meantime; `e` reads both files again.
The same rule applies after editing the target.

**Only the target can be edited**, although comparing allows it for both files: the source of a merge is
never changed from here.

**`P` and saving compare the files again.** For two files of 50,000 lines with 10 % changes that takes one
to two seconds, more than the 0.1 s that every other key needs. `P` says so before it begins. The config
files that this is made for have some hundred lines.

**Quitting with taken groups that are not saved needs a second `q`.** The editor cannot be opened while
there are decisions, since they belong to the text as it was loaded.

**The target is replaced, not written in place.** Writing in place would keep hard links, but an
interruption would leave half a file. The dialog warns if there are other hard links.

**If a property cannot be preserved, nothing is saved.** That includes the owner, when a user edits a
file of somebody else in a directory they may write to. Under another name the result can still be
saved; that file belongs to the user and only they can read it, because nobody said who else may. The dialog says so.

**A base is only ever proposed.** Without `--base` the local cache of ucf and the packages in the APT
cache are searched for the config file. Each find is shown with its origin and version, and the answer
to an empty line is no. "Exactly the file that dpkg recorded" is said only if its MD5 sum is in the dpkg
status; everything else is marked as not verified. If something could not be searched, such as a package
compressed with zstd before Python 3.14, this is said, too. If the base has the same content as the
source, a warning has to be confirmed.

**A candidate for a base that cannot be read or is no text is only named**, together with the reason, and
the search goes on. It says nothing about the files of the user. All sources go through one place in the
code that turns any error into such a message, because nobody knows every error that damaged data can
cause. A package is read up to its end even if the file was found before, since only then damage is
certain to be noticed; with the largest packages that takes a few seconds. Sources above 1 GB and files
above 64 MB in a package are refused by their size alone. How far a small package unpacks is not limited: one
made on purpose can use up the memory. Only root can put it there, no file has been changed at that point,
and `--base` avoids the search.

**A merge with a base uses the comparison of three files** and takes the runs of rows with a difference as
its groups. The first version united the changes of two separate comparisons. That gave the same groups,
but needed a second proof and could have disagreed with the screen.

**`O` and `D` do not work in a merge**, because no filter may hide a group that needs a decision.

**What a base decides is marked as preset** with `*` until somebody confirms or changes it. Only a conflict
is undecided. Taking all replaces the presets, because it says so.

**Changes that touch each other are a conflict**, as the brief says and as git does.

**One difference to git:** in the triple `rsyslog` git finds another alignment with the same number of
changed lines. See [three-way.md](proofs/three-way.md).

**Known limits of saving:**

- Another process can change the target between the last check and the replacement, two system calls later. If it
  writes through a shared memory mapping, the window begins when the changed part was read for the last check.
  Linux has no conditional replacement. A change of nothing but the times is not noticed if it comes in the same
  clock tick as the change before. Exchanging the files and checking afterwards would show a half-decided state to
  other programs.
- Attributes that only the administrator of the whole system can see (`trusted.*`) are lost unnoticed if somebody
  else saves. File flags such as "append only" (`chattr`) are not extended attributes: with `a` or `i` the
  replacement fails and nothing changes, others are not copied.
- In a container, files that belong to `nobody` (65534) are refused, because the system shows the same number for
  all users that the container does not know.
- Files signed by IMA or EVM are refused, because the signature belongs to the old content.
- After a crash a file `.oddline-…` can be left in the directory. It is never read again.
- Saving under another name needs a file system with hard links, because only `link` gives a complete file
  its name without ever replacing another one. On FAT it is refused.

## Comparing more than two files

**Two columns and a bar.** The left column shows the reference, the right one the file chosen by its
digit. Between them there is one symbol per file, always of one character, so `↕≠` becomes `⇅` and equal
lines get a `=`; a space means that neither the file nor the reference has a line in this row.

**In a merge with a base the status bar counts both sides on their own.** The sum of both, which it showed
at first, belongs to no comparison that somebody could check.

**A new reference means a new comparison**, the same as with `--reference`. The alternative, only
calculating the statuses anew, would show a result that depends on the way it was reached.

**Leftover lines are compared in the order of the files.** Lines that the reference lacks are compared
with those that the earlier files have left over. All pairs with the reference are the same as with two
files.

**`U`, `M` and `V` only hide a row if they apply to all files**, so that a difference in a file that is
not shown does not disappear. `n` and `p` follow the file on the right, because its differences are on
the screen.

**Two filters for the odd file.** `O` shows lines whose compared text no other file has at any place, so also
changed ones; at first it left them out, and a changed line is as special as a new one. `D` shows places
where all others have the same line. They are separate, because the answer to "what is new here" is short, and the second
one also shows what is missing.

**No merge blocks in the JSON of more than two files.** They would need a base, and the command `diff`
does not know which file it is.

## Best alignment

**Lines without any partner are dropped, nothing else.** Cutting off equal beginnings and ends, as the
brief suggests, would need another proof, because it can change the number of blocks and the line numbers
that decide between equally good alignments. The search passes such places in a few steps anyway.

**A block is counted per pair of files:** a run of matches in which both line numbers go up by one. With
more than two files there is no other meaning that stays the same when a file is added.

**All pairs of files with up to 5 lines are checked with equal lines, with similar ones up to 4 lines.** All
130,000 pairs of 5 similar lines would take ten minutes of computing time on every check. The random tests cover them.

**A column needs matches that connect its lines.** Lines that do not fit each other are only put side
by side if a line of a third file fits both. Otherwise alignments would differ in pairs that say nothing.

**`proven optimal` is about the value.** If the search was stopped afterwards, the ranking or the
ambiguity may be missing, and the display says so.

**Limits.** Time and memory are measured, so a stopped search can give another result on another
computer. The JSON then contains `"ranking_is_complete": false`, and always the number of alignments and
the limits that were asked for. Without a limit being reached the
result is always the same.

**The quality of the normal alignment** is only calculated up to 5 million pairs of lines, 500,000 pairs
that fit and 200 billion pairs of bytes, which takes up to about three seconds; all three are counts, so
that the JSON stays the same. It is given up as soon as one is exceeded. With `--optimal` it is left out,
because the search finds a bound itself, and within its limits. Merging does without it, as it shows no quality.

**A timer ends the search, wherever it is.** Four reviews found loops that ran for seconds without a look at the
limits, each time a different one. So there are no such looks any more: a signal interrupts the search between any two
steps of Python, and the few results that are used afterwards are right at any time (`docs/proofs/optimal.md`). The
tests interrupt it at single steps all over the search.

**Files with extremely long or extremely many lines are refused by the search.** Comparing two lines and
weighing the normal alignment cannot be interrupted, so with two lines of more than about 150,000 characters, with
two files of 250,000 lines or with nine of 7,000 no time limit could be kept. The comparison itself works for them.

**A search that is started again goes on from the best alignment that is known.** If it is stopped before it has
found out more, the result of the first one stays.

**`--rank` goes up to 1,000.** Nobody looks at more alignments one by one, and the terminal has to load
all of them at once when the search ends. Fewer than K are only called all there are if the search was
complete; otherwise the program says that it was stopped.

**In a narrow window the rank gives way.** Messages, filters and `NOT UP TO DATE` come first. The rank is
shortened to `1/3 ≥82 %, ambiguity ?`, where the `?` stands for "not checked"; `i` shows all of it. While
a message is shown the rank can be missing until the next key.

**A process of its own** does the search for the terminal and the window, so that all keys keep working and
memory is given back. It gets the keys through an open file without a name, because writing them into a pipe would stop the
view until the process has started. It ends when its input is closed, also if the program dies. `multiprocessing` does not
work inside Textual, which replaces the standard error output by an object without a file descriptor.

**`?` in the bar** marks a row with lines that are not together in all alignments of best value. In a
three-way merge the same place shows the decisions, but there is no search in a merge.

## The window

**One list with both columns in each row, not two views that scroll together.** The brief asks for a
prototype of both with 50,000 lines. Measured on the development machine:

| | One `GtkListView` | Two `GtkSourceView` |
|---|---|---|
| First picture | 0.30 s | 0.72 s |
| Jump to another place, median and worst | 64 ms, 107 ms | 40 ms, 105 ms |
| Memory | 87 MB | 274 MB |

In one list the columns cannot drift apart, and rows of the viewmodel are rows of the list. Two text
views need empty lines on both sides, a second scroll bar kept in step, and all text at once. Their
advantage, text that can be selected, is there as well: the pane at the bottom shows the lines at the
cursor completely, and there they can be selected and copied.

With 50,000 lines most keys take 40 to 70 ms in the finished window until the picture is painted, and up to
0.23 s if a filter changes the whole list, because GTK keeps about 200 rows ready. The limit of 100 ms is
one for the terminal, which keeps it.

**The window and the terminal share everything but the drawing.** `viewmodel/session.py` holds the
cursor, filters, search, decisions and saving, `viewmodel/describe.py` all texts. The keys are the same.
Tests compare the rows, and decisions in the whole corpus are made with the actions of the window.

**libadwaita 1.7 or later** (GNOME 48, Debian 13, Ubuntu 25.04), because `Adw.WrapBox` lets the
buttons of a merge break into several lines in a narrow window. An older version is named in the message.
The overview of the keys is a dialog of our own, as `Adw.ShortcutsDialog` needs 1.8.

**PyGObject comes from the system.** It has no ready-made packages on PyPI, so pip would need a compiler
and the headers of GTK. `pipx install --system-site-packages` uses the one of the distribution. The
extra `oddline[gui]` exists for those who want to build it.

**`oddline gui --install`** writes the desktop file and the icons for this user, because a Python package
cannot put them where the desktop looks. It is a separate command, since installing a program
should not change the desktop without being asked.

**Not as root, and no password dialog.** If the target cannot be replaced, a message says so before the
first decision and shows the command for the terminal, which can be selected and copied. It has the full path of
the program, because `sudo` does not look into `~/.local/bin`, where pipx and uv install. The check asks the system
for write access to the directory and tries nothing.

**What was read from a pipe is kept** as long as the window shows it, since a pipe can be read only once. Otherwise
adding a third file to `oddline gui <(a) <(b)` would compare two empty files.

**An editor of the desktop does not say when it is finished**, so the window compares again on F5 instead of
by itself. It also opens at the start of the file and not at the current line, because `Gtk.FileLauncher` cannot
pass a line.

**`oddline gui` is the command, and `oddline --gui` from the brief does the same.** The other commands are
words as well, and only this one has options of its own.

**Without `--base`, a merge in the window starts with a dialog.** It names new versions next to the target and
earlier versions found on this computer, as the terminal asks for them. No base is chosen by itself.

**Colors reach a contrast of 4.5 to 1**, the value of WCAG for normal text, on every color of a row and in
both styles, with and without the cursor. A test takes the colors of the letters and of what is behind them from
pictures of the window. The marks never use only a color: signs that stand for invisible characters also have a
double line below, because an arrow in italics looks like any other arrow. A test compares pictures of both.

**Real key presses are tested on a display of their own**, sent by the compositor as from a keyboard. Calling
the actions had not shown that the list keeps the arrow keys, that text that can be selected keeps Ctrl+F, and that
the keys were dead after a click on a button in the header.

**The list keeps the focus.** Three reviews found other clicks after which the arrow keys walked to a button and Enter
pressed it. So buttons do not take the focus when they are clicked, and dialogs, menus and lists of files give it back
to the list. In the pane at the bottom, whose text can be selected, the arrow keys and Enter do what they do in the
list. Only Tab leads to the buttons.
