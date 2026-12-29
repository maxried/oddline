"""The recorded and downloaded part of the corpus is complete, unchanged and documented."""

import hashlib
import json
import re
from pathlib import Path

import pytest
from rapidfuzz.distance import Indel

from corpus.tools import configs
from corpus.tools.deb import ar_members

LOGS = configs.ROOT.parent / "logs"
CHANGED_LOGS = {
    "cpu-model": b"AMD EPYC-Milan-v2 Processor",
    "cpu-count": b"smp: Brought up 1 node, 4 CPUs",
    "ram": b"[mem 0x0000000000100000-0x000000007ffdffff]  System RAM",
    "machine-type": b"QEMU Standard PC (i440FX + PIIX, 1996)",
    "virtio-blk": b"virtio_blk virtio0: [vda]",
}


@pytest.mark.parametrize("directory", configs.triples(), ids=lambda path: path.name)
def test_config_triple_matches_its_origin(directory: Path) -> None:
    configs.verify(directory)
    base, target, source = ((directory / n).read_bytes() for n in ("base", "target", "source"))
    assert len({base, target, source}) == 3
    assert (directory / "copyright.base").read_bytes()
    assert (directory / "copyright.source").read_bytes()


def test_there_are_enough_real_pairs() -> None:
    assert len(configs.triples()) >= 4
    assert len(CHANGED_LOGS) >= 4
    assert len(configs.triples()) + len(CHANGED_LOGS) >= 10


@pytest.mark.parametrize("directory", [LOGS, LOGS.parent / "pcie-ports"], ids=lambda d: d.name)
def test_logs_match_their_origin(directory: Path) -> None:
    recordings = json.loads((directory / "origin.json").read_text("utf-8"))["recordings"]
    assert {path.stem for path in directory.glob("*.log")} == set(recordings)
    for name, recording in recordings.items():
        content = (directory / f"{name}.log").read_bytes()
        assert hashlib.sha256(content).hexdigest() == recording["sha256"]


@pytest.mark.parametrize(("name", "evidence"), CHANGED_LOGS.items())
def test_targeted_change_is_in_the_log_and_not_in_the_baselines(name: str, evidence: bytes) -> None:
    assert evidence in (LOGS / f"{name}.log").read_bytes()
    for number in range(1, 5):
        assert evidence not in (LOGS / f"baseline-{number}.log").read_bytes()


def test_reference_pairs_are_frozen() -> None:
    """The line numbers are only right for exactly these recordings."""
    made_for = hashlib.sha256()
    for name in ["baseline-1", "baseline-2", *CHANGED_LOGS]:
        made_for.update((LOGS / f"{name}.log").read_bytes())
    made_for.update((LOGS / "similar-pairs.json").read_bytes())
    assert made_for.hexdigest() == (
        "ff16582487926a8e6bc48a18bc74ab428db693fb7c80f457bb836f9fcdac9b47"
    )
    pairs = json.loads((LOGS / "similar-pairs.json").read_text("utf-8"))["pairs"]
    assert set(pairs) == {"baseline-2", *CHANGED_LOGS}
    for name, numbers in pairs.items():
        for side, log in enumerate(("baseline-1", name)):
            used = [pair[side] for pair in numbers]
            assert len(set(used)) == len(used)
            assert max(used) <= (LOGS / f"{log}.log").read_bytes().count(b"\n")


def test_similarity_of_reference_pairs() -> None:
    """These numbers are the reason for a decision in docs/decisions.md."""

    def keys(name: str) -> list[str]:
        # Not read_text: it would drop the carriage returns of the serial console.
        text = (LOGS / f"{name}.log").read_bytes().decode()
        return [re.sub(r"^\[\s*\d+\.\d+\] ", "", f"{line}\n") for line in text.split("\n")]

    pairs = json.loads((LOGS / "similar-pairs.json").read_text("utf-8"))["pairs"]
    similarities = [
        Indel.normalized_similarity(keys("baseline-1")[left - 1], keys(name)[right - 1])
        for name, numbers in pairs.items()
        for left, right in numbers
    ]
    assert len(similarities) == 157
    assert sum(similarity < 0.80 for similarity in similarities) == 9


def test_edit_must_match_exactly_one_block() -> None:
    edit = configs.Edit("reason", "a\n", "b\n")
    assert configs.apply_edits(b"a\nxa\n", (edit,)) == b"b\nxa\n"
    for content in (b"a\na\n", b"xa\n"):
        with pytest.raises(ValueError, match="exactly one block"):
            configs.apply_edits(content, (edit,))


def test_ar_reader_pads_odd_members_and_rejects_damage() -> None:
    def member(name: bytes, content: bytes) -> bytes:
        header = b"%-16s%-12d%-6d%-6d%-8s%-10d`\n" % (name, 0, 0, 0, b"100644", len(content))
        return header + content + b"\n" * (len(content) % 2)

    archive = b"!<arch>\n" + member(b"one/", b"abc") + member(b"two", b"de")
    assert list(ar_members(archive)) == [("one", b"abc"), ("two", b"de")]
    with pytest.raises(ValueError, match="not an ar archive"):
        list(ar_members(b"no"))
    with pytest.raises(ValueError, match="damaged"):
        list(ar_members(archive + b"rest"))
