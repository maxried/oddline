# Similar lines

Code: `heaviest_chain`, `_graded`, `_frame`, `_places_in`, `_places`, `_Ranking`, `_uncrossed`, `_best_pairs`,
`_Search`, `gaps` and `pair_similar` in `src/oddline/engine/similar.py`.

The similarity is `Indel.normalized_similarity` from `rapidfuzz`: for strings a and b it is
2·lcs(a, b) / (|a| + |b|), where lcs is the length of a longest common subsequence. The library computes
it; that `process.extract` without a limit returns all results from `score_cutoff` upwards is assumed.

## Specification of `heaviest_chain(pairs, beside)`

Before: finitely many pairs (left, right, points) with points ≥ 1, at most one per (left, right).

After: a list of these pairs in which left and right both increase strictly (a chain), such that no
other chain has a larger sum of points. Each time that (i, j) and (i + 1, j + 1) are both in a chain, `beside` ≥ 0
is added to its sum. If several chains have this sum, one of them is returned. This choice is a rule without a claim
about the whole chain: of two chains with the same sum and the same last right line, the one is kept whose last left
line comes first.

### Correctness

The pairs are processed by ascending left and, for equal left, descending right. For a set P of
processed pairs and a position r let W(P, r) be the largest sum of a chain in P whose last pair has a
right position ≤ r, or 0.

Invariant, with the lists `ends` = e_1..e_k and `sums` = t_1..t_k: both increase strictly, `chains[x]`
is a chain in P that ends at e_x with sum t_x, and W(P, r) = t_x for the largest x with e_x ≤ r, or 0 if
there is none.

It holds for the empty set. Let p = (i, j, w) be the next pair.

1. A chain that ends with p consists of p and a chain of processed pairs with left < i and right < j. Processed
   pairs with left = i have right > j because of the order, so they cannot be in it. The largest possible sum
   without counting `beside` for p is therefore w + W(P, j − 1). `at` is the number of e_x < j, so by the invariant
   the link to `chains[at − 1]` is such a chain. Only a chain that ends with q = (i − 1, j − 1) gets `beside` for
   p, and then its sum is w + `beside` + the largest sum of a chain that ends exactly with q. `before` has this sum
   and its chain for every pair with left = i − 1: `here` collects them for the current left line, and when the
   next line begins, it becomes `before` if that is the line directly behind, and otherwise nothing is kept.
   `total` is the larger one of the two sums. The first one is right for chains that end with q, too, since W does
   not exclude them; it is only smaller than the second one then.
2. If there is an entry with e_at = j and t_at ≥ `total`, W stays the same, since W(P, r) ≥ t_at for all r ≥ j. Then
   `continue` leaves the lists as they are. With t_at = `total` this is the rule above, since the kept chain was found
   before, with a left line that is not behind i.
3. Otherwise W only changes for r ≥ j, to the maximum of the old value and `total`. `stop` skips exactly the entries
   from `at` on with t_x ≤ `total`; since the sums increase, all further ones are larger. The skipped entries, whose
   ends are ≥ j, are replaced by (j, `total`).
4. Both lists still increase strictly: in front are ends < j whose sums are at most W(P, j − 1) < `total` because w
   ≥ 1. Behind are sums > `total`. Their ends are > j, because an entry with e_at = j either led to `continue` or has
   a sum < `total` and was skipped.

At the end the last entry has the largest sum, which is the result W(all, ∞). Following the links
returns that chain.

### Termination and cost

One pass over the sorted pairs. Every pair adds at most one entry and every skipped entry is removed
for good, so the inner loop has at most m steps in total. Sorting and the binary search take
O(m log m) for m pairs. Inserting into a list moves up to k items, which are single memory moves. The memory is
O(m): the sorted pairs and one link for each of them.

## Specification of `_frame(_graded(matches, lines), lines)`

Lines with the same text, such as a setting that every section has, look alike. Where they belong is only visible
from the lines around them. So before the lines are paired one by one, a chain of pairs is chosen, the frame.

Before: as for `_best_pairs` below. A match is the *best* one of a key if no other match of this key has a higher
rank. A pair of lines whose keys are matched has

- grade 3 if their match is the best one of both keys, and neither line is in another pair with the best match of its key,
- grade 2 if it is the best one of both keys, but there are other such pairs,
- grade 1 if it is the best one of only one of them.

After: a list of such pairs in which left and right both increase, with the grade as points, so that no other such list

- **F1** has more pairs of grade 3; or as many of these and more of grade 2; or as many of both and more of grade 1,
- **F2** or, if all three numbers are the same, more often two pairs that follow each other directly on both sides.

**Correctness.** `_graded` goes through the matches by descending rank, so the first one of a key is a best one, and
`setdefault` keeps its rank. `partners` counts the lines on the other side over all best matches of the key. So the match is
the only pair with a best match for both lines exactly if both counts are 1.

Let L be the number of left lines and b = L + 1. A pair of grade g offers b^g points. A chain has at most L pairs,
so at most L − 1 times two pairs follow each other. Pairs of grade 1 and these times together give at most L·b + L
− 1 < b² points. With pairs of grade 2 as well, at most L pairs give at most L·b² + L − 1 < b³ points, and less
than b points come from the times alone. So the chain with the most points is best by F1 and F2, and
`heaviest_chain` finds it. `test_best_pairs_of_every_small_input` checks F1 and F2 against a second implementation.
No pair of lines is offered twice, since each line has one key and each combination of keys is matched at most
once.

**Cost.** The number of offers is the sum of the products of the numbers of lines. `_round` calculates it first and
subtracts it from `FRAMED`; if not enough is left, there is no frame, and the lines are reported. So all gaps
together have at most `FRAMED` offers, and the search of the whole file as many again. `_graded` sorts all E
matches first, also if there is no frame then. The time is O(E log E + m log m) for m offers, the memory O(E + m),
and E is at most `KEPT` times the number of lines.

## Specification of `_places_in(frame, left, last)`

Before: a frame with at least one pair, left lines in ascending order, and `last`, a position that is not in front
of any right line of the frame. After: a place from 0 to `last` for each of these left lines, so that the places
ascend, not necessarily strictly, and the place of a left line of the frame is its partner.

**Correctness.** `behind` is the number of pairs whose left line is not behind i. Between two neighboring pairs
(i1, j1) and (i2, j2) the place is min(i + j1 − i1, j2). This is j1 for i = i1, ascends, and is at most j2, the
place of i2. Behind the last pair `last` takes the role of j2. In front of the first pair (i1, j1) it is max(0, i +
j1 − i1), which ascends up to less than or equal to j1. It is one pass over the lines and the frame.

## Specification of `_best_pairs(matches, lines, frame)`

Before: `matches` contains each combination of a left and a right key at most once, with a rank and with
points ≥ 1; `lines` gives for both sides the ascending positions of the lines with each key, at least one
for every key in `matches`; `frame` is that of the matches or empty.

After:

- **B1** Every returned pair consists of lines whose keys are combined in `matches`; every line is in at
  most one pair.
- **B2** If a combination (a, b) is in `matches`, then all lines with key a or all lines with key b are
  paired.
- **B3** A pair is only missing because of a pair with at least the same rank: if (a, b) with rank r is
  in `matches`, i has key a and j has key b, then i or j is in a returned pair with a rank ≥ r.

**Correctness.** `accept` removes both lines of a pair from `lines`, so these always contain exactly the unused
lines. `nearby` goes through the unused lines of a left key a, or through those of all right keys that match it,
whichever are fewer, and combines each with the nearest unused lines on the other side. `nearest` returns at least
one line if there is any: the nearest line of a list is directly before or behind the place where `bisect_left`
cuts it, and both are in the slice. This also holds if lines have another place than their position, as long as the
places ascend. They do for all lines with a frame, and without one for the lines of one left key: these belong to
one component, and ⌊n·k/m⌋ grows with n.

B1: the pairs of the frame are matched and use no line twice, since they increase on both sides. The offers combine
unused lines whose keys are in the group. The chain increases on both sides, so it uses no line twice. In the
second loop `nearby` goes through a copy of one side, each line once, and nobody else uses lines of these keys in
the meantime, so the line is unused. The partner is unused as well: on the left it comes from `lines` itself, on
the right from lists from which every used line is removed at once.

B2 and B3: groups are processed by descending rank. Let (a, b) with rank r be in `matches`. If a or b had no unused
line left when its group began, all of its lines are in pairs with a rank ≥ r. This includes the pairs of the frame
that are accepted first: they have grade 2 or 3, so their rank is the highest one of both keys, and that is ≥ r for
a and for b. Otherwise b is among the right keys of a in `rights_of`. In the second loop `nearby` goes through all
unused lines of a, or of all its right keys including b. Each one is paired unless the other side is used up. So
afterwards either all lines of a or all lines of b are in pairs with a rank ≥ r.

**The precondition of `heaviest_chain`** holds: a line has one key, so the lists in `free`, one for each right key
in `rights_of[left]`, have no line in common, and no pair of lines occurs twice. The points are ≥ 1, because a
distance is at most the largest right position, which is less than `much`.

**Which pairs are preferred.** The points of an offer are `much` minus the distance between the right
line and the place that corresponds to the left line. A chain has at most as many pairs as there are
left lines, so the distances of a chain add up to less than `much`. The heaviest chain of the offers
therefore has as many pairs as possible, and among those chains the smallest sum of distances. This
holds for the offers, that is for the `KEPT` nearest partners of each line on the side with fewer lines,
not for all combinations.

**Corresponding places.** With a frame they are those of `_places_in`. Without one, keys that are connected by
matches, also over several steps, form a component. The n-th (from 0) of m left lines of a component corresponds to
the line with number ⌊n·k/m⌋ of its k right lines. This only influences which of several equally good pairs is
chosen. Example: with n different lines on one side and n times the same one on the other, line n is offered line n
and its neighbors, so all of them are paired in order.

**Termination.** All other loops run over finite collections that are fixed before. In `root` every step
goes to the parent of a node. The parents form a forest at any time: a root gets the root of another tree or
itself as its parent, and `root` gives a node the parent of its parent, which is an ancestor of it. Neither
closes a circle, and each step leads closer to the root.

**Cost.** Let n be the number of lines and E the number of matches. A left key with c lines has at most
`KEPT`·c matches, so E ≤ `KEPT`·n. For one rank let P be the number of its right keys and s the number of
their free lines. `nearby` goes through min(c, s) lines, each of which offers at most `KEPT` pairs. `nearest` looks
at no more than K = 2·`KEPT` positions of each list, besides the binary search that finds them.

- If s < c, it merges s lines and looks at one list for each of them: s + K·s positions.
- Otherwise it looks at P lists for each of the c lines, at most K·c·P positions, or, if this is more than s,
  merges s lines and looks at one list: s + K·c positions.

So a rank costs at most min(K·c·P, s) + K·min(c, s) positions. A right key has only one rank for this left key, so
the P of all ranks add up to at most `KEPT`·c and the s to at most n, and min(c, s) ≤ min(c·P, s) as P ≥ 1. **All
ranks together** therefore cost at most min(K·`KEPT`·c², n) + K·min(`KEPT`·c², n) positions. The second loop costs
no more, with 2 instead of K. There are at most n/c keys with c lines, and each term is largest where both sides of
its minimum are equal. So all keys together need O(n·√(K·`KEPT`·n) + K·n·√(`KEPT`·n)) positions, and merging takes
O(log P) for each. For 50,000 lines the first term is 253 million positions, which are only merged; inputs that
reach it took 9 to 24 s. We know of no input that comes near the second one, because every rank uses up all lines
of one side (B2). A single key that fills one side costs O(K·n). Removing a line from a list also moves the lines
behind it, which is up to n single memory moves each time and becomes noticeable from about 200,000 equal lines on.
The test `test_effort_for_repeated_lines` counts the positions in both directions. The memory is O(`KEPT`·n) for
the matches and for the offers of a rank.

`_places` looks at each line and each match once, follows the parents to the roots, whose paths are
halved each time, and sorts the lines of components with several keys.

## Specification of `_uncrossed(pairs, key_of)`

It is used for the lines that have moved. The lines in a gap are left alone: there the chain has already decided,
and a line that is not in order may cross equal ones, for example the setting of a deleted section.

Before: no line is in two pairs; `key_of` gives the key of each line, for both sides.

After:

- **C1** The same lines are paired as before, and each combination of a left and a right key occurs as often as
  before.
- **C2** Two pairs whose left lines have the same key do not cross, and neither do two pairs whose right
  lines have the same key.

**Correctness.** The left lines are paired in ascending order. For a combination (a, b) of keys let r(a, b) be how
often it is still to be used (`counts`), and f(b) the first right line with the key b that is still free. *Invariant:*
the r(a, ·) add up to the number of left lines with the key a that are still to be paired, and the r(·, b)
to the number of free right lines with the key b. It holds at the beginning, and every step takes one from both sides.
So for each left line there is a b with r(a, b) > 0, and each such b has a free line.

- C1: a combination is used until r is 0, and at the end all are.
- C2 for equal right lines: the lines with the key b are given away in ascending order, to left lines in
  ascending order.
- C2 for equal left lines: let i < i' have the key a and get j and j', which has the key b'. When i was paired,
  r(a, b') was positive, and j was the smallest f of all such keys, so f(b') ≥ j. As f only grows and no line is
  given away twice, j' > j.

`firsts[a]` has one entry per b with r(a, b) > 0, with a former value of f(b), which is at most the present one. If the
smallest entry is up to date, it is therefore the smallest f. Otherwise it is replaced by the present value.

**Termination and cost.** Every step of the inner loop brings an entry up to date, and no f changes in it, so there is
at most one step per entry and left line. An entry (a, b) is replaced at most as often as a has lines, and, as f(b) has to
have grown in between, at most as often as b has. If one of both numbers is at most √n, these are at most √n replacements for
each of at most n combinations. Otherwise b is one of fewer than √n keys, so all entries of a together have at most √n
replacements for each line of a. Together these are at most 2·n·√n steps in a heap, each O(log n).
`test_effort_for_pairing_equal_lines_again` counts them. The memory is O(n), as there are at most n combinations.

## Specification of `_Ranking.best(key, similar, count, near)`

It returns the `KEPT` · `count` matches of highest rank for a key with `count` lines, all if there are
fewer: groups of equal rank are taken from the highest down until this limit is reached. The rank
consists of three numbers, compared in this order:

1. the number of equal words at the beginning of both lines, after leaving out the words in front of the
   first one that does not only consist of digits,
2. the similarity of the words without a digit, joined with spaces,
3. the number of common words divided by the number of words of both lines; a word that occurs k times in
   one line and l times in the other is min(k, l) common words, because `_Texts` numbers the occurrences.

Tests compare it with a second implementation of this definition.

If only a part of a group fits in, it does not matter for the specification which. In a complete search
the n-th left line that chooses from the same group takes the matches around the n-th. So if many lines
of one kind face as many of another, line n remembers partner n, whatever else is between them. A group
is recognized by its rank and its first position. In an incomplete search every line only sees a part of
the group, so it takes those near the corresponding place in the whole gap.

## Specification of `pair_similar(left, right, anchors, profile)`

Before: free lines of both sides by ascending position; anchors that increase on both sides and use no
free line.

After:

- **P1** Every line is in at most one pair of `in_order` and `moved` together.
- **P2** `in_order` together with the anchors increases on both sides, so nothing crosses.
- **P3** Every pair has at least the similarity of the profile, and the lines of pairs in `moved` have at least
  `min_chars` visible characters.
- **P4** If `limited` is empty, no two lines are left over that could still form a pair in `moved`.
- **P5** Every left line that was not compared with all free lines of its gap or, if it was searched there, of the
  whole file is counted in `limited`, and so is every left line without a partner if the chain rejected its pair
  and it had more similar lines than are remembered, and every left line with a similar one in a round for which
  there was no frame because of the limit. Not counted is a line that was compared with all others and found a
  partner in a later round, although its best one may have been one that was not remembered.
- **P6** No pair in `moved` could stand side by side: each crosses a pair of `in_order` or an anchor.

**Not guaranteed** is the largest possible sum of similarities over all pairs. That would be an
assignment problem on all pairs of lines. Two short lines in the same gap can also be left over, if the
chain over all pairs of the gaps rejected their partners. If a line without a partner lost it in this
way and had more similar lines than are remembered, a longer memory could have avoided that, so the line
is counted in `limited`. How good the result is, is measured with `./dev quality` instead.

### Correctness

**The search `_Search.pairs(L, R)`** repeats rounds over the lines that are waiting, at first all. A round returns
the best pairs and as waiting those unpaired left lines whose key has more similar keys than are remembered. After
the search of the whole file `_uncrossed` exchanges partners among all pairs of its rounds. By C1 the same lines
stay paired, and every pair still combines two keys that were found similar, with their points. By C2 equal lines
in `moved` never cross each other. Property S: if it adds nothing to `limited`, no two similar lines i of L and j
of R are both unpaired afterwards. Consider the last round in which i was searched; j was among its right lines. As
nothing was limited, a, the key of i, was compared with all right keys and all similar ones were ranked. So its
match with the key of j was used, unless a has more similar keys than are remembered. In the first case B2 says
that i or j is paired. In the second case i is waiting after the round. Then it is searched again, contrary to the
choice of the round, or no right line is left, or it was the last of the `ROUNDS` and i is added to `limited`.

**P1.** Each call of `search.pairs` uses a line at most once: a round does by B1, its lines are deleted before the
next one, and the exchange at the end keeps this by C1. Different gaps have no line in common. The lines of all
accepted pairs are deleted from the free lines, and afterwards only free lines are searched. The last step only
moves pairs from `moved` to `in_order`.

**P2.** `gaps` cuts both sides at the same anchors, so a pair within a gap crosses none of them, and the
pairs of the chain do not cross each other. In the last step `fixed` contains the anchors and `in_order`,
which increase on both sides. A pair is only a candidate if as many fixed pairs are in front of its left
line as in front of its right line, so it crosses none of them. Again the pairs of the chain do not
cross each other.

**P3.** `process.extract` only returns keys from the minimum upwards, and C1 keeps the combinations of keys. Only
the second search adds to `moved`, and it only gets lines that `can_move`.

**P4.** Two free lines at the end that could form such a pair were both free and long enough before the
search of the whole file, contrary to S.

**P5.** `limited` is extended in `_Search._round` whenever fewer than all keys are chosen, the work is used up, not
all similar keys are ranked, or there are too many offers for a frame, whether or not a partner is found. Nothing
is ever removed from it.

**P6.** Suppose a pair p in `moved` crosses neither an anchor nor a pair of the final `in_order`. Then
it was a candidate in the last step and is not in the chosen chain, but crosses no pair of it. With p,
which has at least one point, the chain would be heavier, contrary to the specification of
`heaviest_chain`.

### Termination and cost

Each gap and the whole file are searched in at most `ROUNDS` rounds. For n and m different keys in a round all n·m
pairs are scored if n·m does not exceed what is left of `FULL_SEARCH`, and if their work does not exceed what is
left of `WORK`. Otherwise fewer than 3 · `WINDOW` per left key: `WINDOW` nearby and fewer than 2 · `WINDOW` with
common words, because no further word is used once there are `WINDOW`. If the work is not enough even for that, the
window becomes smaller: with L and R the sums of the lengths of the left and right keys, w = `work`·m / (3·L·R). A
left key of length l then has fewer than 3·w candidates of about R/m characters, together l·`work`/L, so that every
line gets its part of the work. This holds for right keys of about the same length and w ≥ 1. The window is at
least 1, so for still longer lines, or if the lengths differ, the first ones can use up the work. The others are
reported. Each search that fits into the rest of `FULL_SEARCH` is subtracted from it; it is counted once for all
gaps together and once for the whole file. So with N free left lines O(`FULL_SEARCH` + `ROUNDS` · `WINDOW` · N)
pairs are scored. The sum of the products of the lengths is limited by `WORK` over all searches together, which
bounds the time for scoring. For each key either all similar keys are ranked, or only `KEPT` of them if they do not
fit into the rest of `RANKED`; both are subtracted from it. Like `FULL_SEARCH` it counts once for all gaps together
and once for the whole file. Ranking two keys that were scored before takes time in proportion to their words, for
the beginning and the common words, and compares the words without a digit, which are together not longer than the
key. `RANKED` limits the number of these pairs, not their words. So many similar lines with many words take
longest: 2 x 1,700 variants of one line with 280 words of one letter (1 MB per file) took 207 s, and two tables
like `/proc/interrupts` with 1,700 lines and 40 columns 30 s, all pairs right. The words themselves need memory in
proportion to the text.

A key can be empty, for a line that a rule replaces completely. Then there may be no work at all, which
counts as 1 for the size of the window.

The word index holds at most `RARE_WORDS` entries per right key. The rarest words are those with the fewest keys
on the right, where the candidates are. For each left key at most `KEPT` partners
are kept per line, together at most `KEPT` · N. The cost of `_best_pairs` is above.

All limits count work, never time, and no result depends on the order of a set. Words are sorted by a
total order. The keys follow the order of the lines, the matches the order of the keys, and all sorting
is stable or by position. Groups are dictionaries, whose order follows the matches, and
`nearest` breaks ties by position. The same input therefore always gives the same result.
