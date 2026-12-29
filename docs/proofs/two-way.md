# Two-way comparison: sections, entries and merge blocks

Code: `sections` in `src/oddline/engine/sections.py`; `blocks`, `_moved`, `_joined` and `_pair_up` in
`src/oddline/engine/diff.py`.

The longest common subsequence itself comes from `rapidfuzz` (`LCSseq.opcodes`) and is not proven
here. What is used of it is stated as an assumption and tested.

## Assumptions about the library

For arrays `a` (length n) and `b` (length m) of unsigned 64-bit integers, `LCSseq.opcodes(a, b)`
returns a finite list of operations, each with a tag, a range of `a` and a range of `b`:

- **L1** The ranges of `a`, in list order, are adjacent and cover 0..n; the same holds for `b` and
  0..m.
- **L2** An operation tagged `equal` has two ranges of the same length, and the items are equal in
  pairs.
- **L3** The total length of the `equal` operations is the length of a longest common subsequence.
- **L4** No operation has two empty ranges.

`test_all_short_inputs_against_the_textbook_recurrence` checks the result for all 132,496 pairs of
sequences up to length 5 over three symbols, `test_random_inputs_...` for longer random ones.

## Specification of `sections(left, right)`

Before: two finite sequences of hashable items whose equality agrees with their hash.

After, with the result s_1..s_k:

- **S1** The left ranges are adjacent and cover `left`; the right ranges cover `right`.
- **S2** In a section with `equal = True` both ranges have the same length, and the items are equal in
  pairs.
- **S3** In a section with `equal = False` no item of the left range equals an item of the right one.
- **S4** Neighboring sections have different `equal` values, and no section is empty on both sides.
- **S5** The total length of the equal sections is that of a longest common subsequence.

## Correctness

**Numbering.** `numbers.setdefault(item, len(numbers))` is evaluated for the items one after the
other. A new item gets the current size of the dictionary, which is larger than all numbers given
before; a known item gets its old number. So two items have the same number exactly if they are equal,
and a common subsequence of the numbers is one of the items and vice versa. The numbers are below
n + m and fit into 64 bits.

**Loop.** Invariant after each operation: the sections in `result` satisfy S1 for the part covered so
far, S2, and S4. An operation with a new `equal` value is appended; S1 follows from L1, S2 from L2, S4
from L4. If the value is the same as in the last section, that section is replaced by one from its own
start to the end of the operation. By L1 the operation starts where the section ended, so S1 is kept;
for equal sections the lengths and the pairs of both parts add up, which gives S2; the neighbor before
is unchanged, which gives S4.

**S5** follows from L3, because merging does not change the total length of the equal parts.

**S3.** Suppose item x occurs at i in the left range and at j in the right range of a section with
`equal = False`. All pairs of the equal sections before lie before i and j, all later ones after them.
Adding (i, j) to these pairs gives a common subsequence that is longer by one, contrary to S5.

## Moved lines

`_moved` gets the free lines, those without an equal partner in order, and returns pairs (i, j).

- **M1** Each i and each j occurs at most once: every i is visited once, and `pop` removes j.
- **M2** Both lines of a pair have the same key, with at least `min_chars` visible characters.
- **M3** For each key the pairs are in order: the k-th free occurrence on the left gets the k-th free
  one on the right, because the lists are filled from the end and emptied from the end.
- **M4** A key that occurs exactly once in each file and has `min_chars` visible characters is always
  paired. Either both occurrences have a partner in order; then they are paired with each other, because
  a line is only paired with an equal one there. Or one of them is free. Its partner is then free too,
  since it could only have been paired with a line that does not exist. So `places[key]` has
  exactly one item, which is popped.

A file with mixed but unique, long enough lines thus has neither `added` nor `removed` nor `changed`.

## Entries

Specification: **E1** every line of every file is in exactly one entry. **E2** From one entry to the
next the numbers of the left lines increase, and so do those of the right lines that are in order.
**E3** The lines of an entry with two lines that are in order have equal keys or belong to a pair of
similar lines; the entries of the first kind are as many as a longest common subsequence has items.
**E4** Two files with the same keys only give entries with two lines, the n-th with line n of both.

`_pair_up` has two maps, `in_order` and `moved`, from left to right indexes. Their left indexes are
different from each other, and so are their right indexes: `well_placed`, `_moved` and `pair_similar`
get what the ones before left over, and each of them uses a line at most once (A1 in `anchors.md`, M1, P1).
Pairs in `in_order` increase on both sides (A1 in `anchors.md` and P2).

With more than two files `_pair_up` also gets anchors, see [n-way.md](n-way.md). Here there are none, so
there is one gap with all lines, and `sections` is called once.

At first there is one column per line on the left. `_joined` visits each of them once and yields exactly
one entry with it. For the right side, `behind` is the first index that has not been handled. Invariant:
every right index below `behind` that is not in `moved` has exactly one entry. `new_columns(stop)`
yields the missing ones up to `stop`, and the pair with `stop` itself follows. Since `in_order`
increases, `behind` never decreases and nothing is skipped or repeated; the call at the end covers the
rest. The right lines in `moved` have their entry at the place of the left line. This gives E1, the
invariant of the data model, and E2. E3 follows from
A1 in `anchors.md`, by which the pairs with equal keys are a longest common subsequence, and P3. For E4, the longest common
subsequence of two equal sequences is the whole sequence. So no line is without a partner, `well_placed` changes
nothing, and nothing is left over for `_moved` and `pair_similar`.

## Merge blocks

`blocks` compares the original bytes and uses the same choice of equal lines as the entries. `decode` gives
different texts for different bytes, so two keys are equal exactly if the bytes are. Let (i_1, j_1) .. (i_k, j_k)
be the pairs of `well_placed` and (i_0, j_0) = (-1, -1), (i_k+1, j_k+1) = (n, m). When the loop handles pair t, `start` is
(i_t-1 + 1, j_t-1 + 1). A block is the part between two neighboring pairs, that is
start[0]..i_t and start[1]..j_t, unless both ranges are empty. By A1 in `anchors.md` the pairs increase on both sides, so
these are valid ranges.

- **B1** Every line is either in one block or belongs to a pair of equal lines. Replacing the left range by the
  right range in all blocks therefore turns the left file into the right one.
- **B2** Two blocks are separated by at least one line that is equal in both files, because a pair lies between
  them. A block is empty on at most one side.
- **B3** No line of the left range of a block equals one of the right range. Otherwise this pair would fit between
  the neighboring ones and make the common subsequence longer, contrary to A1 in `anchors.md`. So no block could be
  split further.

Consequence for the size of a comparison: by A1 in `anchors.md` no other comparison that keeps the order has fewer
changed lines. The limit "at most 10 % more than `diff --minimal`" is met with 0 %.

## Termination and cost

Each loop runs once over a finite sequence. Apart from the library call the cost is O(n + m) hash
operations in time and O(n + m) in space, but `_pair_up` also calls `well_placed` and `pair_similar`, whose costs are in
[anchors.md](anchors.md) and [similar.md](similar.md) and can be much larger. `blocks` calls `well_placed` once more, so the
JSON of two files takes longer than the comparison. The library needs O(n·m / 64) time for its bit-parallel
recurrence in the worst case.
Its memory is not documented, so it was measured on shuffled lines: 6 MB for 2 x 50,000 and 19 MB for
2 x 200,000 lines, which is far from quadratic.

Not guaranteed: which of several longest common subsequences is found. The choice is deterministic:
`opcodes` depends only on its input, and so do `well_placed` and `pair_similar`, see `anchors.md` and `similar.md`.
