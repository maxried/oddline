# Proofs

Every self-written algorithm has a proof here: specification, correctness, termination, cost. A
change to the code changes the proof in the same commit. Algorithms from a library are not proven but
tested against their contract.

| Document | Code | Tests |
|---|---|---|
| [two-way.md](two-way.md) | `engine/diff.py`, `engine/sections.py` | `tests/test_diff.py` |
| [anchors.md](anchors.md) | `engine/anchors.py` | `tests/test_anchors.py` |
| [similar.md](similar.md) | `engine/similar.py` | `tests/test_similar.py` |
| [view.md](view.md) | `viewmodel/table.py`, `viewmodel/view.py` | `tests/test_view.py` |
| [highlight.md](highlight.md) | `engine/profiles.py`, `viewmodel/highlight.py`, `viewmodel/text.py` | `tests/test_view.py`, `tests/test_text.py` |
| [n-way.md](n-way.md) | `engine/diff.py`, `viewmodel/table.py` | `tests/test_n_way.py` |
| [three-way.md](three-way.md) | `engine/merge.py`, `viewmodel/merge.py` | `tests/test_three_way.py`, `tests/test_merge.py` |
| [optimal.md](optimal.md) | `engine/optimal.py`, `engine/diff.py` | `tests/test_optimal.py`, `tests/enumeration.py` |
| [merge.md](merge.md) | `engine/merge.py`, `engine/save.py`, `viewmodel/merge.py` | `tests/test_merge.py`, `tests/test_save.py` |
