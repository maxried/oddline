# Which equal lines belong together

Code: `_Limits`, `_similar`, `_all_pairs`, `_places`, `_near_pairs`, `_best_choice` and `well_placed` in
`src/oddline/engine/anchors.py`.

There can be many longest common subsequences of the same length. `well_placed` chooses one that leaves
lines that were edited in place opposite their old version.

## Specification of `well_placed(left, right, equal, known, minimum)`

Before: the lines of both sides by ascending position; `known`, pairs of other lines that increase on both sides, of
which there are none for two files; and `equal`, the pairs of a longest common subsequence between each two neighbors in
`known`. So "longest" always means: among those that cross no known pair.

After, for the returned pairs and the set `limited`:

- **A1** The pairs are a longest common subsequence: both lines of a pair are equal, the pairs increase on both
  sides, and there are as many as in `equal`.
- **A2** A pair of `equal` whose text occurs once in each file is still there. These pairs are called *certain*.
  Together with the known pairs they divide both files into gaps.
- **A3** Take a gap with a pair of `equal` and with a line that has no partner in `equal`, and let no limit be
  reached in it. Look at all chains, that is sets of pairs of this gap that increase on both sides, whose lines are
  equal or have at least the similarity `minimum`. The returned pairs are the equal ones of a chain that is best by
  these criteria, of which each one only decides if all before it are the same:
  1. the number of equal pairs,
  2. the number of equal pairs whose text occurs once on each side of the gap,
  3. the number of other pairs,
  4. the sum of the similarities of these other pairs in units of 1 / `SCALE`, plus 1 for each time that a pair
     directly follows another one of the chain on both sides, or directly follows or precedes a certain or known pair. So
     lines stay together if the similarity does not decide.
- **A4** If a limit is reached in a gap that has lines without a partner in `equal` on both sides, `limited`
  contains those on the left. If only one side has such lines, all lines of the other side are in every longest
  common subsequence. Then no similar pair is possible, only which equal lines are beside each other can get worse,
  and nothing is reported.

With a limit A1, A2 and A4 still hold, but the choice is only a good one, or that of `equal`.

The result depends only on the input: `heaviest_chain` sorts the offers by position, and no pair of lines is
offered twice. So it does not matter that `_near_pairs` goes through a set of texts in any order. As in
`similar.md` it is assumed that `process.extract` without a limit returns all results from `score_cutoff` upwards.

## Correctness

**A2.** `result` starts with the certain pairs, and pairs are only ever added to it.

**A1.** `gaps` divides both sides at the certain and the known pairs, so pairs from different gaps do not cross
each other or one of these. A pair of `equal` that is not certain lies in one gap with both lines, since it crosses
none of these. Within a gap `some` is a longest common subsequence: with a longer one, all of `equal` would become
longer. Either `some` stays, or `_best_choice` replaces it. It remains to show that this returns as many pairs.

Both `_all_pairs` and `_near_pairs` offer all pairs of `some`: the first one offers all equal lines, because their
similarity is 1, and the second one starts with `equal`. Let k be the smaller number of lines on the two sides, o =
k · (`SCALE` + 1) + 2, u = o · (k + 1) and m = u · (k + 1), which are `longest`, `one`, `rare` and `much`. An equal
pair has m points, and u more if its text occurs once on each side. Another one has o points and those of criterion 4.

- A chain has at most k pairs, so at most k − 1 times two pairs follow each other. Only the first pair can follow a
  certain or known one, and only the last pair can precede one. The similarities add at most k · `SCALE`. So
  criterion 4 gives at most k · `SCALE` + k + 1 < o points.
- Criteria 3 and 4 together give less than k · o + o = u points, and with criterion 2 less than k · u + u = m.

So of two chains the one that is better by the criteria has more points. `heaviest_chain` returns one with the most
points (`similar.md`). `some` is one of the chains that are possible, so the result has at least as many equal
pairs, and it cannot have more, since they are a common subsequence. Only these are returned, and they increase on
both sides.

**A3.** Without a limit `_all_pairs` returns all pairs of lines whose texts have at least the similarity `minimum`:
`_similar` compares each left text with each right one, and `product` combines all their lines. These are the pairs
of all chains in A3. The rest was shown for A1.

**A4** follows from the code: `limited` gets these lines exactly if `_all_pairs` returns `None` and both sides have
such lines.

## The limited search

If the pairs are too many, `_near_pairs` only offers some. Each text gets its `SIMILAR` most similar ones among the
texts of the lines without a partner in `equal`, from both sides. Of two texts the lines of the one with fewer
lines each get the `SIMILAR` nearest lines of the other one, or the `NEAR` nearest if the texts are equal. "Near"
refers to the places from another longest common subsequence. For it, every text joins the group of the text most
similar to it, and the texts of a group count as equal. In a run of equal lines of which some were edited, every
line then has its own place. A line without a partner there has the place of the last one in front of it that has
one, or 0.

The search in vain does not count against the limits of the limited one, which has its own `_Limits`.

How good this choice is, the tests measure: `test_edited_paragraphs_keep_their_place`,
`test_every_third_line_of_long_runs_changes` and others with both searches.

## Termination and cost

All loops run over finite lists. Comparing texts is limited by `SCORED` pairs and `WORK` steps for all gaps
together, and once more for the limited search, which compares each pair twice. `_all_pairs` counts the pairs of
lines before it creates them, so it creates at most `PAIRS` for all gaps together, and what it does in vain is
limited by `SCORED`.

Let n be the number of lines. The limited search creates at most 2 · `SIMILAR` · `SIMILAR` · n + `NEAR` · n + n =
41·n offers: for a pair of texts the lines of the text with fewer lines get `SIMILAR` offers each, the search from
either side returns at most `SIMILAR` texts for a text, lines with the same text get `NEAR`, and the pairs of
`equal` are added. The chain takes O(m log m) time for m offers, and the memory is O(m). The second longest common
subsequence costs as much as the first one.

Measured for the whole comparison with 50,000 lines per file. All of these use the limited search and say so.

| Lines | Edited | Time | Memory |
|---|---|---|---|
| Runs of 100 times `unit web17: health check state good` | half | 5 s | 399 MB |
| same | 90 % | 7 s | 485 MB |
| same, a blank line behind each | all | 5 s | 379 MB |
| A block of 50 such lines again and again | half | 7 s | 379 MB |
| same, a blank line behind each | all | 7 s | 373 MB |
| 4,000 texts such as `service worker pool number 17 is ready now`, every second line blank | 60 % | 8 s | 318 MB |
| Such texts in random order on both sides, 1,000 or 4,000 | all or half | 7 to 16 s | 162 to 362 MB |
| 20 to 25,000 texts of eight random words in random order, every second line blank | half to all | 3 to 11 s | 105 to 232 MB |

Just below the limit of a million pairs, with 990 equal lines per file that were all edited, it is 3.4 s and 223
MB, and up to 343 MB with nine different texts between blank lines.

## Tests

`test_every_short_input_gets_the_best_choice` checks A1 to A3 for all pairs of sequences up to length 5 over three
symbols, two of them similar, against a table that tries every pair of lines.
`test_every_input_gets_the_best_choice` does so for longer random ones, and
`test_as_many_lines_stay_equal_in_a_limited_search` checks A1 for the limited search. `test_limits_are_reported`,
`test_nothing_is_tried_beyond_the_last_limit` and `test_all_gaps_together_have_one_limit` check A4.
