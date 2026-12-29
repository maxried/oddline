# Three-way merge: blocks and their origin

Code: `origin_of` and `PRESETS` in `src/oddline/engine/merge.py`, `Merge.of` and `_blocks` in
`src/oddline/viewmodel/merge.py`.

There is no algorithm of its own for three files. Base, target and source are compared like any other
three files, with the base as the reference ([n-way.md](n-way.md)), and the blocks of the merge are the runs
of rows with a difference ([merge.md](merge.md)). So the screen and the merge cannot disagree.

Let B, T and S be the lines of base, target and source. A *change* is a block of the comparison of B with
T or of B with S alone. It has a range in B, which is empty for an insertion. Two changes *touch* if the
start of each range is not behind the end of the other. So two insertions at the same place touch, and so
do changes of neighboring lines.

## Specification

The result c_1..c_n has a range per file for each block, and an origin.

- **D1** Outside of the blocks the three files are equal: the lines between two neighboring blocks,
  before the first one and behind the last one are the same in B, T and S.
- **D2** Between two neighboring blocks there is at least one line.
- **D3** The range in B of a block is the union of a chain of changes in which each touches the part
  before it. Every change is in exactly one block.
- **D4** T differs from B in a block exactly if a change of the target is in it, and S accordingly. The
  origin is `SOURCE` or `TARGET` if only this side differs, `BOTH` if both do and are equal, and
  `CONFLICT` if both do and are different.

## Correctness

**D1 and D2** are the specification of `_blocks`: what is not in a block belongs to equal sections, which
have at least one row, and an equal row has a line of every file.

**D3.** By the specification of the comparison of several files, a line of B is equal to a line of T in it
exactly if it is in the comparison of B with T alone, and the same holds for S. So a line of B is in no
change exactly if its row is equal in all files, that is, outside of the blocks. Hence each change is
completely in the range of one block: a line between two of its parts would be a line of B in no change.
Insertions belong to the block at their place: rows without a line of B lie between the rows of the two
lines of B around them, and they are not equal.

Now let the changes of a block be sorted by their start, and assume that one starts behind the largest end
e so far. Then the line e of B is in no change, its row is equal in all files, and it separates the block.
This contradicts that a block is one run. So each change touches the part before it, and together they
cover the range, because a line that is in no change is not in the block.

**D4.** If a side has no change in the block, its lines there are the ones of B. If it has one, they
are different: otherwise all lines of the block would be equal in pairs, which gives more pairs than an
alignment with a change in this place, contrary to S5 in [two-way.md](two-way.md). So the comparisons of
`origin_of` decide which sides have changed something, and the cases of D4 follow. The first two conditions
cannot both hold, since each block has at least one change.

## The laws

With the preset choices, `Merge(B, T, S)` is the target with all `SOURCE` blocks taken over:

- `Merge(B, B, S) = S`: there are no changes of the target, all blocks have the origin `SOURCE`. If all
  blocks are taken, the result is S, because outside of them T and S are equal (D1).
- `Merge(B, T, B) = T`: all blocks have the origin `TARGET` and are kept.
- `Merge(B, X, X) = X`: the comparison of two files is deterministic, so both sides have the same changes,
  all blocks have the origin `BOTH`, and the target is kept.

In general the result contains every change that only one side made. No change is lost without a word:
where both sides differ from the base and from each other the block is a conflict, stays as in the
target and counts as undecided.

## Compared with `git merge-file`

git unites changes in the same way, so the same alignment gives the same blocks. The alignment can
differ if there are several longest common subsequences. The tests compare the results with conflict
markers byte for byte; the markers are only made by the test. In 300 generated cases and 10 real triples
there is one difference:

- **rsyslog**: the package has rewritten a section with several blank lines and comment signs. There are
  two alignments with the same number of changed lines. Both tools report one conflict; its limits
  differ by some lines that the other tool regards as a separate change of the source. A test checks
  that both alignments have the same size.

## Termination and cost

One pass over the rows and one comparison of the lines of each block, so O(|B| + |T| + |S|) in addition to
the comparison of the files.

## Tests

`tests/test_three_way.py` checks D1 to D4 and the laws for all pairs up to 5 lines, all triples up to 3
lines over 3 lines, random files, the generated cases with their known results and conflicts, and all
real triples. `tests/test_merge.py` checks decisions, undo and saving with a base in the same inputs.
