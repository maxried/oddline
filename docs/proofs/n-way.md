# Comparing three to nine files

Code: `_pair_up`, `_Column`, `_joined` and `_entries` in `src/oddline/engine/diff.py`, `_odd_files` in
`src/oddline/viewmodel/table.py`.

The entries start with one *column* per line of the reference r. Then the other files are added one by
one. A column belongs to the reference if its first line does; otherwise it was made for a line that the
reference and all earlier files lack.

## Specification

- **W1** Every line of every file is in exactly one entry.
- **W2** From one entry to the next the numbers of the lines of each file that are in order increase.
- **W3** For every file f, the pairs with the reference and their status are the same as if only r and f
  were compared.
- **W4** Let e be an entry without a line of the reference, k the key of its first line, with at least
  `min_chars` visible characters, and f a file that was added after the one of the first line. If f has
  no line in e, then there is no entry that starts with a line of f and the key k.
- **W5** With two files the result is that of [two-way.md](two-way.md).

## Correctness

**Adding a file f.** `known` pairs the columns of the reference with the lines of f, `new` the other
columns with the lines that are left over. Both are results of `_pair_up`, so each column and each line
has at most one partner (E1), and the pairs in order increase on both sides. The pairs of `new` cross
none of `known.in_order`, because these are the anchors: `gaps` only offers lines between two
neighboring anchors to each other, and `pair_similar` accepts a pair as in order only if it does not
cross any. So all pairs in order of `pairs` together increase as well.

**W1.** `_joined` goes through the columns and yields each of them once, with the line of f if it has a
partner. `new_columns(stop)` yields a new column for all lines from `behind` to `stop` that are not in
`moved`. Lines in order are never among them: the pair with the next line in order is handled exactly at
its place, and then `behind` is the line after it. So each line of f is in exactly one column. The slots
of earlier files stay.

**W2.** The order of the existing columns stays, and new ones have no lines of earlier files, so nothing
changes for these. The lines of f in order appear in ascending order: those with a partner because the
pairs increase, those between two of them because `new_columns` yields them in order between these two.
`entry` can only mark a line as not in order, which removes a number from an ascending sequence.

**W3.** `_pair_up` gets the lines of the reference and of f, and nothing else, as with two files. Only then `at` replaces the
numbers of the lines of the reference by those of their columns, which are in the same order: `_joined` keeps the order of the
columns, and all columns of the reference exist from the beginning. The pairs with the reference do not change later. The status uses
the keys, the bytes and whether *both* slots are in order. The slot of f is in order exactly if the pair
is. The slot of the reference is only marked as not in order if all others are; so if the slot of f is
in order, the one of the reference is, too, and both together are always the value of the slot of f, as
with two files.

**W4.** After equal lines in order have been paired, `_moved` pairs free columns and free lines with the
same key until one side has none left (M3). Similar lines are only looked for after that. So when f is
added, there cannot be both a column with the key k that gets no line of f and a line of f with the key
k that gets a new column. Later files add no lines of f and make no columns that start with one.

**W5.** The first file added has no other columns to be compared with, so `new` is empty.

**What is not promised.** A leftover line is compared with the first line of a column only, not with all
of them. Three lines of which each is similar to the next one, but the first is not to the third, can be
in two entries, depending on the order of the files. The pairs with the reference are not affected (W3).

## Specification of `_odd_files`

A file is odd in an entry if all other files have a line there, all these lines have the same key, and
its own one is different or missing. With more than two files there is at most one: if x and y were both
odd, a third file z would have the same key as y (because x is odd) and the same as x (because y is), so
x and y would have the same key, contrary to x being odd.

The set of keys, with None for a missing line, must have exactly two members for this; that is checked
first because it is quick.

## Specification of `_own_lines`

A file has an own line in a row if it has a line there whose key is in no other file, at any place. The
counter counts each key once per file, so it is 1 exactly for the keys that are in one file, and that is
the file of the row. This is one pass over all lines and one over all rows.

## Termination and cost

With F files of up to N lines there are F - 1 comparisons with the reference, with N lines on each side,
and as many with the leftover lines. These are the lines of all earlier files that the reference lacks, up to
(F - 2)·N, against at most N. So if the files have little in common, the time grows with F² instead of F:
nine files with 5,000 unrelated lines each took 14 times as long as two. Nine files of 50,000 lines with
12 % changes take 12 s. The other loops run once over the columns, whose number is at most the number of all lines; each has F slots.

## Tests

`tests/test_n_way.py` checks W1 to W4 for all triples of files up to 3 lines over 3 lines, generated
groups of 3 to 5 files with every file as the reference, nine real logs and random groups of 3 to 9 files.
Statuses, differences and navigation are checked with every reference and every two files in
`tests/test_view.py`, W5 was also checked with the JSON of all pairs in the corpus, which has not changed by a byte.
