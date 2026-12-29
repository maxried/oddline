# Merging and saving

Code: `merged` in `src/oddline/engine/merge.py`, `Merge` and `_blocks` in
`src/oddline/viewmodel/merge.py`, `replace` and `create` in `src/oddline/engine/save.py`.

Let T and S be the lines of target and source, and B the ones of the base if there is one.
What a base adds is in [three-way.md](three-way.md).

## Specification of `_blocks(table)`

Before: `table` has the rows of a comparison that ignores nothing and finds no moved lines (`FOR_MERGE`).

After: the *sections* are the longest runs of rows that are all `equal` in every file, or that all have
another status in some file. The ranges of the sections cut all files completely, in order and without
overlap. The lines of an equal section are the same bytes in all files. The result has the
other sections, the *blocks* b_1..b_n, in order, and for each row the number of its block or none.

**Correctness.** Without moved lines each entry has one row (R2 in [view.md](view.md)), and in each file the
numbers of the rows from top to bottom are 1, 2, 3 … (R1). So a run of rows has a range of consecutive lines
in each file, which begins where the run before it ends; `lines_before` gives its limits. A row is `equal`
in a file if it has a line of it and of the first file and their keys are equal. If nothing is ignored, the key is the line itself.
The code goes through the runs with `groupby`, and two neighboring runs always differ in their kind.

**Termination and cost.** One pass over the rows, so O(|B| + |T| + |S|) time and memory.

The groups that the JSON output calls blocks come from a second function, `blocks` in
[two-way.md](two-way.md). Tests compare both for two files.

## Specification of `merged(target, source, blocks, choices)`

Before: `blocks` are the blocks of `target` and `source`, with one choice for each.

After: the result is the concatenation of one part per section: for an equal section and for a block
that is not taken the lines of the target, for a taken block the lines of the source.

**Correctness.** Invariant of the loop: `result` is the wanted text for all sections in front of line
`done` of the target, and `done` is 0 or the end of a block. A block that is not taken changes nothing;
its lines are added later by a slice of the target. A taken block adds the lines of the target from `done`
to its start, which are exactly the equal sections and the blocks not taken since then, and then its
lines of the source. At the end the rest of the target follows, again only equal sections and blocks
not taken.

**Consequences.**

- **M1** If all blocks are taken, the result is the source, byte for byte: every section contributes
  its lines of the source, since both sides of an equal section have the same bytes.
- **M2** If no block is taken, the result is the target, byte for byte.
- **M3** The result does not depend on the difference between *kept* and *undecided*.

**Lines without an end.** Only the last line of a file can lack its line feed. If it is taken into the
middle of the result, it would join with the next line. This cannot happen: such a line l is the last
one of its file. If it is in a block of the source, that block is the last section, because no line of
the source follows, but an equal section behind it would contain at least one. So nothing follows it in
the result. The same holds for the last line of the target in a block that is not taken. If l is in an
equal section, it is the last line of both files, and that section is the last one.

**Termination and cost.** One pass over the blocks; each line is copied at most once.

## Specification of `Merge`

A decision is a choice and whether it is only a preset. The state is `decisions`, with one for each
block; `past` and `future` are sequences of states.

- **U1** Every method that decides returns the same object if no decision changes, and otherwise adds
  exactly the former state to `past` and empties `future`. Confirming a preset is such a change, although
  the choice and so the result stay the same.
- **U2** After d changes of the state, d times `undone` gives the initial decisions, and then d
  times `redone` the last ones, both including what is a preset.

**Correctness.** U1 is the code of `_with`. U2: consider the sequence `past` + (`decisions`) + `future`.
`undone` and `redone` move the current place by one and leave this sequence unchanged. After the d
decisions it consists of the d + 1 states in their order, with nothing in `future`.

`blocks` belongs to the comparison and is the same in all states, so equal choices give equal results.

**Termination and cost.** Every method goes at most once through the blocks or rows, and copies the
references to the d states in `past` and `future`: O(n + d) per step. Each state holds one reference per block, so d
decisions about n blocks need O(d·n) memory: 8 MB for 1,000 decisions about 1,000 blocks.

## Specification of `saved_comparison()`

After: a comparison of the result with the other files in which every line of every file belongs to
exactly one entry, in order (**A1**). Its blocks are, in order, the ones of this merge that are not taken,
each with the same lines and the same ranges of the other files, and with a base also blocks in
which target and source have the same lines (**A2**).

**Correctness.** Without moved lines the entries are the rows (R2 in [view.md](view.md)), so each one has
its block, and their line numbers ascend in every file. The code goes through them once and gives the
result one line for each entry of a taken block that has a line of the source, and one for each other entry
that has a line of the target. Within a section these are all lines of that file in order, so altogether the
lines of `merged`, numbered from 1. An entry without any line is left out, which can only happen to lines of the
target in a taken block; all lines of the other files stay. That is A1.

In a taken block target and source now have the same bytes in every row. Without a base such a row is
*equal*; with one it is that or belongs to a block in which target and source are the same. All other rows
have the same lines as before and so the same status. Next to a block there are only equal sections, so
the blocks that are not taken are runs of the same rows as before, which is A2.

The number of lines with a limited search belongs to the search before saving. It stays as long as a block is
left, and is 0 if both files are equal and there is no base.

**Termination and cost.** One pass over the entries.

## Specification of `carried_to(table)`

Before: `table` compares a new content of the target with the same other files, after saving or editing.
After: a block has the decision of the old merge if that had a block with the same lines in every file, at
the same place of the base and of the source. Any other block starts as in a new merge, but is
*undecided* where that would take it. There is nothing to undo.

- **A3** A block that is taken has been taken before, for exactly the same lines. After `written()` no block is taken.
- **A4** A decision that stays was made for exactly these lines. Two different blocks of one merge cannot be
  mistaken for each other: an equal section with at least one line of the source is between them, so
  their ranges of the source start at different lines.
- **A5** With the table of `saved_comparison()` all blocks that were not taken have the decision that they had.
- **A6** After saving, that is after `written()`, the result is the content of the target, whatever `table` looks like. So
  a second time no line is written twice, and nothing that somebody has refused in the first place.

**Correctness.** A3 is the only way in which the code assigns `TAKE`. A5 follows from A2 and A4. A6: `written`
replaces `TAKE`, so by A3 no block is taken, and M2 holds. Without it a new search could find a block that looks like
one that was written just before: if somebody else changes the file directly after saving, an added line that equals
its neighbor can be found on the other side of it.

A5 follows from A2 and A4. After editing the files are compared again. Then a block can lose its decision if
the new comparison divides the lines differently. It is undecided, which changes nothing in the
result (M3) and is shown.

**Termination and cost.** One pass over the blocks of both merges, whose lines are looked up in a table:
expected time O(|T| + |S|).

## Saving

`replace(target, content)` gives the path of the target new content.

- **S1** At every moment the path leads to a file with the complete old or the complete new content.
- **S2** The new file has owner, group, mode and all extended attributes of the old one that the system
  shows to this process, which include access control lists and capabilities.
- **S3** If `SaveError` is raised, the target is unchanged. Every error that the system reports up to and
  including the `rename` and every state of the file that forbids saving is raised as `SaveError`; after the
  `rename`, errors of the system only make the result false. Any other exception, such as `MemoryError` or
  `KeyboardInterrupt`, can come from any place. Then the target is the old or the new file (S1, S2).
- **S4** If the target has been changed since `read_target`, it is not replaced. A change means that content, owner,
  group, mode, attributes or the place of the file are different, or its times at the resolution of the file system.

`create(path, content)` makes a new file.

- **S5** At every moment nothing or a file with the complete content has this path.
- **S6** A file that has the path already is never changed; `SaveError` is raised instead.

**Correctness.** All writing goes to a new file with a random name that `O_EXCL` guarantees not to have
existed. The only call that affects the path of the target is `os.replace`, which is `rename(2)` within
one directory. POSIX demands that it is atomic for other processes: the path always leads to the old or
to the new file. That the file is complete at that time follows from the loop of `_write_all`, which
only ends when nothing is left.

S1 also has to hold after a sudden end. If the process ends before the `rename`, the path still leads to
the old file and a file `.oddline-…` can be left over, which only its owner can read until its mode is
set. If the system ends, the order on the disk matters: `fsync` of the new file has returned before the
`rename`, so its content and properties are on the disk when its name can be. Whether the `rename`
itself is on the disk is confirmed by `fsync` of the directory. If that fails, the function returns
false and the user is told.

S2: the new file gets the properties that `read_target` found, not those of whatever has the path at the moment of saving.
`_set_properties` reads all properties of the new file again after setting them and compares them with the wanted
ones, so it does not depend on the order or on what a file system silently ignores. By S4 the target still has them
at the last look. Linux shows attributes named
`trusted.*` only to the administrator of the whole system, so others lose them unnoticed; this is one of the known
limits in `docs/decisions.md`. In a user namespace, such as a container, the system shows every owner that has no
number there as `overflowuid`, usually 65534, which can also be the number of a real user of the namespace.
`_can_be_unknown` refuses this number unless the namespace knows all numbers, and the same for groups. An access
control list with such a user cannot be written, so it is refused as well. S3: an error of the system up to the
`rename` is turned into `SaveError`. If `rename` reports an error, it has not taken place. After it the code only
removes the temporary name, which does not exist any more, and syncs the directory; both do not pass on errors of
the system. So a `SaveError` always comes from before the replacement. Other exceptions pass through at any place,
and S1 and S2 hold at every moment.

S4: directly before the `rename` the target is read again completely. It has to be the same in path, content,
owner, group, mode, attributes, device, inode, size, number of links and times. The last steps of the reading look
at the attributes, then where the name leads, and then at everything else about the open file. So everything that
`replace` would lose is compared itself. The times would not be enough: the time of the last change (`ctime`) comes
from a clock that some file systems only read once per tick, some milliseconds, so that two changes can have the
same one, and a process that has mapped the file into its memory with `MAP_SHARED` can write to a page that is
already dirty without a new time.

S5 and S6: `create` writes to a temporary file in the same way and then calls `link(2)` for the path, which
is atomic and fails if the path exists, even as a symbolic link that leads nowhere. The temporary name is
removed afterwards; after a sudden end it can be left over as a second name of the complete file.

**What remains.** After the last look at the properties the file is closed and replaced. Between these two calls
and the look another process could still change the target; for a symbolic link that is made to lead elsewhere the
look at the properties is part of this window too. For writes to a file that is mapped into memory, and for a
change of content or attributes in the same clock tick as the change before, the window begins as soon as the
changed part has been read for the last time. Linux offers no replacement on condition; see `docs/decisions.md`.

The proof relies on the kernel and the file system keeping to POSIX and on `fsync` telling the truth. The
tests let every single system call fail or end the process there.

**Termination and cost.** The loops of `_read_all` and `_write_all` end because every step reads or writes at
least one byte of a finite file, and there is one step per attribute. The content is written once and read
twice, once for the comparison directly before the `rename`.
