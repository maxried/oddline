# Arrangement of the lines on the screen

Code: `build_rows` in `src/oddline/viewmodel/table.py`, `View.visible` in
`src/oddline/viewmodel/view.py`.

## Specification of `build_rows(entries, file_count)`

Before: the entries of a comparison. Every line of every file is in exactly one entry (E1 in
[two-way.md](two-way.md)), and from one entry to the next the numbers of the lines that are in order
increase in each file (E2).

After, with the result r_1..r_k, where `numbers[f]` of a row is the line that file f shows in it:

- **R1** In each file f the numbers in the rows, from top to bottom and without the empty places, are
  exactly 1, 2, ..., the number of lines of f.
- **R2** The lines of an entry that are in order share one row. Every moved line has a row of its own,
  which names no line of another file.
- **R3** Every row refers to the entry of its lines, and no row is empty.

R1 is the criterion "each line exactly once on its side with the right number".

## Correctness

`moved[f]` maps the number of every moved line of f to its own row. By E1 no number has two rows.

Invariant of the second loop, at its beginning and after each entry, for each file f: the rows in
`result` contain exactly the lines 1..`done[f]` of f, each once and in this order; and every line of f
above `done[f]` that is not in `moved[f]` belongs to an entry that is still to come.

- **Beginning.** Nothing is shown and `done[f]` is 0. All lines belong to an entry (E1).
- **An entry whose line in f is in order, with number n.** By E2 the lines of the earlier entries that
  are in order have smaller numbers, and by the invariant they are shown, so n > `done[f]`. The lines
  between `done[f]` and n are not in order: such a line would belong to an entry that is still to come,
  but by E2 the numbers in later entries are larger than n, and this entry has only line n in f. So
  all of them are in `moved[f]`, and `moved_lines_before` finds each one and yields it in order. Then
  `done[f]` = n, and the row with n is appended after all files have been handled. No other row with a
  line of f gets between them, because the rows of moved lines only contain a line of one file.
- **An entry without a line of f that is in order** changes neither `done[f]` nor the rows of f.

After the loop, the lines of f above `done[f]` are all in `moved[f]`. If there are any, the largest key
of `moved[f]` is the last line of f, and the last loop shows all of them. If there are none, that key is
at most `done[f]`, and nothing is added. This gives R1. R2 and R3 hold because each row is made either
for one moved line or from the lines of one entry that are in order, and only if there is one.

## Specification of `View.visible`

A row is hidden if the statuses of all files are hidden, or if a filter for the file on the right is
active and does not let it through. Every row has at least one status. What follows
holds for any condition that depends only on the row.

- **V1** The items, from top to bottom, stand for all rows: an integer for the row itself, a
  `HiddenRows` for a maximal run of hidden rows. No row is left out or repeated.
- **V2** `lines_in` says how many lines each file has in exactly the rows of a `HiddenRows`.
- **V3** For every file the shown lines and the numbers for all `HiddenRows` add up to its lines.

`shown` has one byte per row, 1 if it is shown and otherwise 0. The regular expression in `_runs` finds
a run of one of the two values at every place and takes as many equal bytes as there are, so it splits the
positions 0..k-1 into adjacent maximal runs with the same value. A hidden run becomes one item, any other run
all of its positions, which gives V1. `lines_before[f][i]` is the
number of lines that f has in the rows before i, so the difference between the end and the start of a
run is the number of lines that f has in it: V2. By R1 every line is in exactly one row, by V1 every row is
either shown or in one run. This gives V3, for every set of hidden statuses.

`position_of` relies on V1: the first rows of the items increase, and an item covers everything up to
the first row of the next one. So the last item whose first row is not after the row contains it.

## Specification of `View.differences`

The result contains the maximal runs of adjacent positions on the screen whose rows are shown and in
which a file in one of the two columns has a status that is not in `UNREMARKABLE`, from top to bottom.
`_runs` returns maximal runs of equal values, and those with the value 1 are kept. `difference_at`
finds the last run that starts at or before a position and checks that it contains it. `next_difference`
returns the first start behind the position, `previous_difference` the last start in front of it, both
by bisection.

The key `n` first scrolls through a run that is longer than the screen and goes to the next run only
when the last row of the run has been on the screen. So walking with `n` from the top shows every
row with a difference. This needs the cursor to be on the screen, because then the first row below the
screen is in the run of the cursor or behind it. `Body.show` scrolls to the cursor, and if the mouse
scrolls, `Body.watch_scroll_y` moves the cursor to the nearest row on the screen.

## Termination and cost

Every call of `moved_lines_before` increases `done[f]` up to a bound, all other loops run over finite
sequences. With N lines in all files and F files `build_rows` needs O(F · N) time and space, because
every row has a tuple of F numbers. `visible` needs O(F · k) for k rows. Measured for 2 x 50,000 lines:
0.7 s for all tables together, once per comparison, and 13 to 35 ms for a new filter. For 9 x 50,000 lines
these are 2.5 s and up to 40 ms.

## Tests

`tests/test_view.py`: `assert_nothing_is_lost` checks R1 and V1 to V3 for every combination of filters
and `assert_rows_agree_with_the_comparison` R2 and R3. Both run for all pairs of files up to 5 lines
over 3 lines and for random files, the first one for the whole corpus as well. `tests/test_tui.py`
compares what a terminal really shows with these rows.