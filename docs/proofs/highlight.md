# Highlighting inside a line

Code: `parts_between` and `key_parts` in `src/oddline/engine/profiles.py`, `_changed_words` and `line_marks`
in `src/oddline/viewmodel/highlight.py`, `Line` in `src/oddline/viewmodel/text.py`.

## Specification of `key_parts(profile, raw)`

Let t be the decoded line and k its comparison key. The result is a list of parts (key, line, placeholder):

- **H1** The ranges `key`, one after the other, are exactly 0..|k|, without gaps or overlaps, and none
  is empty.
- **H2** For a part without placeholder both ranges have the same length and t[line] = k[key].
- **H3** For a part with a placeholder k[key] lies in the replacement text of a rule, and `line` is the
  text that the rule has replaced, including the text that earlier rules had replaced inside of it.

**Correctness.** By induction over the rules. Without a rule k = t, and the single part (empty if t is)
fulfills H1 to H3.

`parts_between(parts, a, b)` with 0 ≤ a ≤ b ≤ |k| returns the parts cut down to a..b. The ends of `key`
increase, so the bisection finds the first part that ends behind a, and the loop stops at the first one
that starts at b or later. In between each part overlaps a..b. By H1 the results cover a..b without
gaps. For parts without placeholder both ranges are shifted by the same `offset`, which keeps H2. For a
placeholder the full `line` stays: H3.

A rule replaces the spans s_1 < s_2 < ..., which do not overlap and are not empty: a prefix has at most one, `finditer`
returns them in this way, and `_spans` leaves out empty ones for both kinds of rules. The new key is the text between the spans, taken
over, and one replacement text for each span. `found` contains the same in the same order: the old parts
between the spans, and one placeholder of the length of the replacement for each. As a span is not
empty, `hidden` has at least one part. Its first and last part limit the text of the line that is
replaced, since the `line` ranges increase in the same order as the keys. Then all parts are numbered
again, and those that became empty are left out. This gives H1 to H3 for the new key. The line ending is
not touched by a rule and stays the last part, because the text behind the last span is taken over up to
`size`.

## Specification of `_changed_words(left, right)`

- **H4** The words of `left` outside of its ranges and the words of `right` outside of its ranges are the
  same sequence.
- **H5** With up to `MAX_WORDS` words on both sides it is as long as possible.
- **H6** If all ranges on both sides are empty, the lines have the same words.

Up to the limit the operations of `LCSseq.opcodes` describe a longest common subsequence (assumed of the
library, as in [two-way.md](two-way.md)): the "equal" ones cover the same words on both sides, in the
same order, and the others cover the rest of each side. Above the limit `start` is the length of the
longest common beginning, and `same` the number of equal words at the end that lie behind `start` in
both, at most `limit - start`. So beginning and end do not overlap in either line, and what remains on
both sides is the common beginning followed by the common end. H6 is H4 without ranges. A range is empty
where only the other line has additional words.

## Specification of `_words(key, parts)`

The words, one after the other, are the key. Each placeholder is one word, and it is never equal to a word of
the text, even if the text contains the same characters. By H1 the parts cover the key without gaps, so a
run of parts without placeholder is one piece of the key, and `_WORD` divides any text without a rest.
It does not matter whether something was removed inside of such a run.

## Specification of `line_marks(comparison, entry, file, other)`

Each character of the line gets one mark:

- **CHANGED** if it stands for changed words of the comparison key, compared with the line of the file
  `other` in the same entry; if that has none, nothing is changed. `View.line` chooses the reference, and
  for the reference itself, or if it has no line there, the file in the other column;
- otherwise **NORMAL** if it occurs in the comparison key itself, and **IGNORED** if not.

`_changed_words` gets the line of the file with the smaller number first, whichever of the two lines the
marks are for. Several common subsequences can be equally long, but the same call gives the same one. So for two
lines that are compared with each other the characters with the mark NORMAL are the same on both sides.

The rest follows directly from H1 to H3: at first all marks are IGNORED, then all parts without placeholder
become NORMAL, then all parts that overlap changed words become CHANGED. If a placeholder is changed,
all of the text that it stands for is marked. This only happens if it is not among the common words, that
is, if the other line has no such placeholder in its place, because equal placeholders are equal words.
An empty range marks nothing: it lies between two words, so no placeholder contains it, and the part of
other text that contains it is cut down to nothing.

**Consequence.** If the keys of two lines differ, at least one of them has a mark CHANGED: otherwise by
H6 they would have the same words.

## Specification of `Line`

`pieces_near(c)` returns a column d ≤ c and all pieces from the one that begins in column d.
`column_of(p)` returns the column of the piece that contains the character at position p.

If all characters are printable ASCII, each is one piece of width 1, so column and position are the
same. Otherwise `_places` holds the true column and position of every `STEP`-th piece, recorded while going
through the pieces once, as far as needed: every piece has at least one column and stands for at least one
character, so the next place that is not recorded yet is at least `STEP` behind the last one, for the column and
for the position. If the wanted one is nearer than that, no missing place could be in front of it. What `pieces` yields from a position on depends only on the text from there on and
the column (for a tab), provided that the position is the beginning of a piece, and it always is.
Bisection finds the last recorded place not behind the wanted one; `column_of` goes on from there piece
by piece and adds the widths.

## Termination and cost

All loops run over finite sequences; in `parts_between` the index grows with every step. For a line of
length n with p parts and s spans, `key_parts` needs O(p + s·log p) per rule besides the search for the
pattern. `line_marks` needs O(n) for the marks and the words plus the comparison of the words. This is
done once per line, and file next to it, and `Table.line` keeps the result. After that, drawing w
columns only looks at fewer than `STEP` + w pieces and searches the marks for a change with
`bytes.find`. A piece has at most 1 + `MAX_ACCENTS` characters or is a short stand-in, so its size does
not depend on the line. Measured with lines of 1 MB: up to 1.5 s when they first appear, then 13 to 43 ms
per key.

## Tests

`tests/test_view.py`: `test_parts_of_the_comparison_key` compares with a mapping of each single
character (H1 to H3), and `test_parts_of_every_short_key` does so for all texts up to length 5 over 3 characters.
`test_what_is_not_marked_occurs_in_both_lines` checks H4 to H6 for random lines, and
`test_changed_words_of_every_short_pair` for all pairs of lines up to length 5 over 3 words, both with and without the
limit for long lines.
`test_placeholders_are_marked_like_words` compares whole lines that contain the characters of a placeholder, and
`test_lines_have_marks_exactly_if_their_keys_differ` the consequence and the equal NORMAL characters for
all real pairs.
`tests/test_text.py` compares `Line` with the complete text, with places after each piece, every third
and every 1000th. `tests/test_tui.py` reads the highlighting from a real terminal.