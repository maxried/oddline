# Best alignments of two to nine files

Code: `src/oddline/engine/optimal.py`, `aligned` and `_all_columns` in `src/oddline/engine/diff.py`.

## Specification

A *match* is a pair of lines of different files whose keys are equal or at least as similar as the
profile demands. It is worth 1000 points if they are equal, otherwise 1 to 999.

A *column* contains at most one line of each file and at least two lines, and its matches connect all of its lines.
An *alignment* is a set of columns such that no line occurs twice and the columns can be put in one sequence in
which the lines of every file ascend. In other words: say that c has to stand in front of d if some file has a
smaller line in c than in d; then no chain of this relation leads back to its start. For two files that only means
that no two columns cross. From three files on it means more: of the files "a c", "b a" and "c b", no two of the
columns for a, b and c cross, as any two share only one file, but a has to stand in front of c, c in front of b and
b in front of a. All lines that are in no column stand alone; their places among the columns are not part of the
alignment, so alignments never differ only in the order of gaps.

The *value* of an alignment is the sum of the points of all matches within its columns. A match of the
lines i and j of two files starts a *block* if the lines i − 1 and j − 1 of the same files are not a match
of the alignment. Every alignment has a canonical order: repeatedly take the lexicographically smallest
column among those left in front of which no other one left has to stand (there is one, as no chain leads
back to its start), where a missing line counts as larger
than any line.

One alignment is better than another if it has the higher value, or else fewer blocks, or else the
lexicographically smaller sequence of columns in canonical order ("earlier line numbers").

`best_alignments(files, minimum, known, count, limits)` returns

- **O1** if `is_complete`: exactly the `count` best alignments, the best first, or all if there are
  fewer;
- **O2** always: alignments with their right value and number of blocks, the first at least as good in
  value as `known`; and no alignment has a higher value than `bound`;
- **O3** if `ambiguous` is not None: exactly the matches that are in some, but not in all alignments
  with the best value.

So "proven optimal", which is shown if value and bound are equal, is true by O2, also if the search was
interrupted afterwards. It is a statement about the value; `is_complete` is the one about the ranking.

## Weights

Value and blocks are combined in one number, the *weight* w(A) = `VALUE` · value − blocks with `VALUE` =
2³⁰. Every block starts with a match, so there are at most as many blocks as matches. Even nine files
with 100,000 lines each have fewer than 2³⁰ matches in an alignment, and the tables below would need
more than 10¹² bytes for them. So blocks < `VALUE`, a higher weight means a better alignment by the
first two criteria, and `_value` and `_blocks` get both numbers back. Every block has a match with at
least one point, so w(A) ≥ 0, and only the empty alignment has the weight 0.

## The problem gets smaller

`_Problem` drops all lines that match no line of another file. They are in no column, so the alignments
stay the same. `follows` remembers which of the lines left were neighbors in the original file, and only
such neighbors can continue a block. No other reduction is made. In particular, equal beginnings and ends
are not cut off, since that could change the ranking.

## The bound for two files

For the files e and f let R(i, j) be the highest weight of a sequence of matches that increases in both
files, using only lines from i in e and from j in f, and B(i, j), for a match (i, j), the highest weight of
such a sequence that begins with (i, j), without subtracting the block that (i, j) itself starts. Then

- B(i, j) = `VALUE` · points + max(R(i + 1, j + 1), B(i + 1, j + 1) if the latter is a match and both
  lines follow directly), because the next match either starts a block or continues this one;
- R(i, j) = max(R(i + 1, j), R(i, j + 1), B(i, j) − 1 if (i, j) is a match), and 0 at the ends.

`_pair` computes both from the last line to the first. The row R(i, ·) is stored from the end of f, so that
it ascends. A match changes the row from its own place on, up to the first entry that is at least as
large, which is the maximum. B only uses the row of i + 1.

For two files, the matches of an alignment are such a sequence and its weight is the one defined above.

## The graph

A *node* consists of the number of lines used in each file, and one bit per pair of files. The bit is set if
the last used lines of both files are a match and the next line of both follows directly and is a match too.
A *step* adds a column of unused lines and skips the unused ones in front of them. It gains `VALUE` · points
for each match of the column, minus 1 for each that starts a block: one that starts a block is recognized
by the bit not being set or a line being skipped.

**G1. The paths from the start are the alignments with an order of their columns, and the sum of the
gains is the weight.** A path uses the lines of every file in ascending order, so its columns are an
alignment. The other way round an alignment has at least one such sequence by definition, and each of
them is a path. Matches (i − 1, j − 1) and (i, j) can only be separated by steps that use neither file, since
there are no lines between them. Such steps leave the bit as it is. Any other step with one of the two
files sets it anew.

**Bound of a node.** For each pair h(pair) is R at the unused lines, or B if the bit is set and B is
larger, and h is the sum of all pairs.

**G2. Admissible:** no way from a node on gains more than h. The matches of the way in one pair of files
are an increasing sequence of unused lines. Its first match saves a block only if the bit is set and it
is at the first unused lines, and that is the case B. So the pair gains at most h(pair).

**G3. Consistent:** the *loss* h(u) − gain − h(v) of a step from u to v is a sum over pairs that are all
≥ 0. If the pair has no line in the column, nothing changes and the loss is 0. If it has a match (i, j),
then its part of gain + h(v) is B(i, j), minus 1 if it starts a block. This is at most h(u): R(u) ≥ B(i,
j) − 1 for all unused i, j, and without a new block the bit is set and h(u) ≥ B(i, j). If it has one
line or two that do not match, it gains nothing, the bit is cleared, and R does not grow with fewer
lines. `_match_loss` and `_extend` compute exactly these parts.

So w(A) = h(start) − all losses of the steps − h(end) for each path of A.

**G4. `_NextColumns` finds every step with a loss of at most `slack`.** `_choose` tries each combination
of candidates and stops only if the parts of the loss for pairs that are already decided exceed the
slack; by G3 the others cannot make up for it. `_finish` keeps those that matches connect. A line is
only left out by `_candidates` if every column with it loses too much: it has a match with a line of
another file o in the column, and the loss is at least that match's plus, for each other file x, h(u) −
R(line, first unused line of x). That is right for x without a match, because R does not grow, and with
one, because B − 1 ≤ R and a skipped line starts a new block; if no line is skipped, 0 is used. These
sums do not fall from line to line, which justifies `break`.

## Search

`_Search` is A* with the priority p(node) = weight gained so far + h. By G3 the priority never rises along
a path. So a node has its highest priority when it is taken from the queue first, as in Dijkstra's
algorithm, and `steps` is filled once per node.

**S1. When `run` ends, all paths of alignments with w(A) ≥ `threshold` consist of nodes and steps that
were found.** Let the path of A reach u, which was found. Its priority there is at most p(u), and it is
at least w(A) ≥ `threshold`. So u was taken from the queue, and the next step loses at most p(u) −
`threshold`, which is the slack for u. The threshold only rises, so steps found with a lower one are
more than needed.

**S2. The threshold may rise to `_threshold(value(best))` = `VALUE` · (v − 1) + 1.** An alignment with
the value v weighs at least that much, one with a smaller value less. So afterwards exactly the
alignments with the best value are above the threshold, whichever they are. For the same reason the
search can start with the value of `known` or `_greedy`.

**S3. `bound` is right at any time.** An alignment below the threshold has at most the value of the best one known.
The path of any other either consists of nodes taken from the queue, then its end was compared with `best`, or it
has a first node that is still in the queue with a priority ≥ w(A). Between two rounds of `run` all steps of the
nodes taken so far are complete, so there the highest priority in the queue is right. `bound` is only set there,
and as priorities never rise along a path, the one of the round before is still right while a round is unfinished.
`best` and `best_node` are set in the same round, before `bound` sinks below them. Before the search the bound is
h(start), and before the tables exist 1000 for each line of the shorter file of each pair. With O2 for `weigh`,
which only applies the definition, O2 follows.

`_Keys.scores` compares each two different keys once, the shorter one with the longer one, but only if they can
stand in different files, since no column contains two lines of one file. It does that in portions of the keys that
are left; every key behind the current one is in exactly one of them.


**`_Graph`** keeps the steps that can be part of an alignment above the threshold: `least` is the
smallest loss from a node to an end. Nodes are visited by descending number of used lines, so the nodes
behind a step come first. By S1 it contains all paths of alignments above the threshold. It can contain
more, because the slack uses the best way to a node.

## Ambiguity (O3)

After `run(only_best=True)` the graph contains all paths of best value. `gains` are the points of each
step: the gain in weight is `VALUE` · points − (new blocks), of which `_value` takes the points. `ahead`
and `behind` are the highest points before and after a node. A step is on a path of best value exactly
if both and its own points add up to the value, and a path ends at a node exactly if `ahead` has the
value there, as every step has points. `ways_to` · `ways_on` is the number of paths of best value
through a step.

A match is in at most one step of a path, so `uses` is the number of paths with this match. An alignment
can have several paths, but all of them have the same matches. So a match is in all alignments of best value
exactly if it is in all paths.

## The K best (O1)

**K1. Two columns without a common file:** the smaller one is the one with the smaller first file,
because the other has no line there.

**K2. A path is in canonical order exactly if there is no column d behind a column c such that d is
smaller than c and has no file in common with c nor with any column between them.** If there is one, d
could be taken instead of c: a column that has to stand in front of d shares a file with d, so it is
neither c nor between them, and as it is in front of d it is in front of c. If the order
is not canonical, let c be the first column where the canonical order takes another one, d < c. Nothing
in front of d has to stand there except what comes before c. So d has no file in common with c and the
columns between.

`_blocked` keeps the sets of files with which a column d would be such a case: after a column with the
files S, the ones blocked before that have no file in common with S, and those that have none in common
with S and a smaller first file. By K1 and K2, the paths of `ranking` that never take a step with a
blocked set are exactly the ones in canonical order, one per alignment.

**K3. Order.** The ways that begin with one step keep the order of the ways behind it: the step adds the
same loss to all of them, and they all have the same first column. So the ways of a state are one sorted
sequence per step and the way that ends here, and merging them gives them in order without building more
than `count`. `ways` holds for each state the `count` best ways to an end, compared by loss, then by
the first column, then by the rank of the rest behind it. From one state a column leads to one state, so
for equal loss and column the order of the rests decides, which is the lexicographic one by induction.
Two ways with the same loss are never a prefix of each other, because a longer one has more points. The
best `count` ways need only the best `count` ways of the states behind. As w(A) = h(start) − loss, less
loss means more weight.

**K4. Complete.** All alignments above the threshold are among the ways of the start, and all others of
these ways weigh less, so they come later; `ranking` stops there. If that gives fewer than `count`, the
threshold is lowered and the search repeated. At 0 every alignment is above it. A repeated search yields the
same alignments again, followed by more, because the order does not depend on the threshold; so only the
new ones are added. If a limit stops the ranking, those that were added so far are the first ones of it.

## Afterwards: moved lines

`_all_columns` puts every other line alone in front of the next column with a line of the same file, so
each file keeps its order. `aligned` then lets each file look for partners among the lines that stand
alone, with `_pair_up` as in [n-way.md](n-way.md), but uses only its `moved` pairs. So the lines in
order stay exactly those of the alignment, and the properties W1 and W2 there hold for the same reasons.

## Termination and cost

Every step uses at least two more lines, so paths are finite. There are finitely many nodes, and each is
expanded once. The threshold falls by at least 250 points per repetition, twice as much each time, until 0.

The tables take O(n · m) time and space per pair of files. In the worst case the search is exponential
in the number of files, which cannot be avoided (the problem contains the longest common subsequence of
many sequences). With few changes it hardly leaves the best path.

For the K best, with Z states and T steps between them, `ranking` keeps up to K ways per state and builds at most
one more per step than it keeps, so it takes O(K · Z) space and O((K · Z + T) · log T) time. Following the K ways
to their ends takes O(K · length). Z is at most the number of nodes times the sets of blocked files that occur. A
timer looks at time, memory and cancelling every 0.05 s and ends the work between any two steps of Python, wherever
it is. That is safe, because only these results are used afterwards: `bound`, `best` and `ambiguous`, which are
replaced at once by complete values; `found`, to which one complete alignment after the other is added; and from
the first search `bound`, see S3, and the way to `best_node`. Each node on it was reached from the one that
`before` names, so it is the way of an alignment at any time, and its value is calculated anew. Only two steps
cannot be interrupted: one portion of the scores, which has more than 10⁹ pairs of bytes only if a single pair of
lines has, and weighing the known alignment at the start. `is_too_large` refuses files for which they need more than
5 · 10¹⁰ pairs of bytes, where a pair of lines counts as 2 · 10⁵ more. Measured, that takes 0.1 to 0.8 s for Latin,
Cyrillic and Chinese letters; bytes are counted because letters of other scripts take longer. So nine files can
have about 6,900 short lines and two files 250,000. The tables of so many lines hardly ever fit into the memory
limit, so little is lost by that. Memory is measured, not estimated:
the resident pages of the process. If a limit is reached, the best alignment so far is returned with the bound of
S3.