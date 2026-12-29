"""Profiles: what is ignored is counted, and nothing important is ever ignored."""

import json
import os
import re
import subprocess
import sys
import warnings
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from corpus.tools import generate
from oddline.engine.diff import compare, rule_counts
from oddline.engine.errors import InputError
from oddline.engine.model import Comparison, Status
from oddline.engine.profiles import NONE, Profile, comparison_key, parse_profile, select
from oddline.engine.read import source
from tests.corpus_files import LOGS, compare_cases, config_triples, log, real_pairs

LOG_PROFILES = ("dmesg", "journal")


def built_in(name: str) -> Profile:
    return select(name, [])


def compared(left: bytes, right: bytes, profile: str = "auto") -> Comparison:
    sources = [source("left", left), source("right", right)]
    return compare(sources, select(profile, sources))


def statuses(comparison: Comparison) -> list[Status | None]:
    return [comparison.status(entry, 1) for entry in comparison.entries]


def counts(comparison: Comparison) -> dict[str, int]:
    ids = [rule.id for rule in comparison.profile.rules]
    return dict(zip(ids, rule_counts(comparison, 1), strict=True))


# --- Criteria of the brief ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case", generate.retimed_cases(generate.DEFAULT_SEED), ids=lambda c: c.name
)
def test_logs_that_differ_only_in_time_have_no_differences(case: generate.CompareCase) -> None:
    left, right = case.files
    comparison = compared(left, right)
    assert comparison.profile.name in LOG_PROFILES
    assert set(statuses(comparison)) <= {Status.EQUAL, Status.MASKED}
    assert Status.MASKED in statuses(comparison)
    assert not comparison.is_different()


@pytest.mark.parametrize(
    "case",
    [
        *generate.retimed_cases(generate.DEFAULT_SEED),
        *(case for case in compare_cases()[:100] if case.family == "kernel"),
    ],
    ids=lambda case: case.name,
)
def test_rule_counters_are_exact(case: generate.CompareCase) -> None:
    """Compare with the texts that the generator noted for each line."""
    left, right = case.files
    comparison = compared(left, right)
    noted = [
        {
            entry.lines[file]: {rule: t[file] for rule, t in entry.rule_text.items()}
            for entry in case.truth
        }
        for file in range(2)
    ]
    expected = {rule.id: 0 for rule in comparison.profile.rules}
    for entry in comparison.entries:
        old, new = entry.slots
        if old is not None and new is not None:
            before, after = noted[0][old.number], noted[1][new.number]
            for rule in before | after:
                expected[rule] += before.get(rule) != after.get(rule)
    assert counts(comparison) == expected
    assert sum(expected.values()) > 0


HYPERVISOR_LINES = [
    "pci 0000:00:01.0: BAR 0 [mem 0xfebd4000-0xfebd4fff]",
    "BIOS-e820: [mem 0x0000000000100000-0x000000003ffdffff] usable",
    "ACPI: RSDP 0x00000000000F52A0 000014 (v00 BOCHS )",
    "x86/fpu: Supporting XSAVE feature 0x004: 'AVX registers'",
    "smpboot: CPU0: AMD EPYC-Rome-v4 Processor (family: 0x17, model: 0x31, stepping: 0x0)",
    "pci 0000:00:02.0: [1af4:1001] type 00 class 0x010000 conventional PCI endpoint",
    "Memory: 988184K/1048056K available (18432K kernel code, 2938K rwdata)",
    "DMAR: DRHD base: 0x000000fed90000 flags: 0x0",
]


@pytest.mark.parametrize("name", LOG_PROFILES)
@pytest.mark.parametrize("line", HYPERVISOR_LINES)
def test_addresses_ranges_bars_and_features_stay_visible(name: str, line: str) -> None:
    """Changing any single digit of such a line must change the key."""
    start = {"dmesg": "[    1.500000] ", "journal": "Dec 23 17:00:01 guest kernel: "}[name]
    profile = built_in(name)
    key = comparison_key(profile, f"{start}{line}\n".encode())
    assert key.endswith(line + "\n")
    for match in re.finditer(r"[0-9a-fA-F]", line):
        other = "1" if match.group() != "1" else "2"
        changed = f"{start}{line[: match.start()]}{other}{line[match.end() :]}\n"
        assert comparison_key(profile, changed.encode()) != key


SYSLOG = "Dec 23 17:00:01 "

RULES = [
    # Profile, rule, line, its key, the same line with another value for only this rule
    ("dmesg", "kernel-timestamp", "[    1.5] a", "a", "[    2.5] a"),
    ("dmesg", "kernel-timestamp", "<6>[    1.5][   T12] a", "a", "<4>[    1.5][   T12] a"),
    (
        "dmesg",
        "iso-timestamp",
        "2026-12-23T17:00:01,270481+01:00 IOAPIC[0]: apic_id 0",
        "IOAPIC[0]: apic_id 0",
        "2026-12-23T18:00:01,270481+01:00 IOAPIC[0]: apic_id 0",
    ),
    (
        "dmesg",
        "wall-clock-timestamp",
        "[Tue Dec 23 17:00:01 2026] some text",
        "some text",
        "[Tue Dec 23 17:00:02 2026] some text",
    ),
    (
        "journal",
        "syslog-timestamp",
        "Dec 23 17:00:01 host a[x]: 1 b",
        "host a[x]: 1 b",
        "Dec  3 17:00:01.12 host a[x]: 1 b",
    ),
    (
        "journal",
        "iso-timestamp",
        "2026-12-23T17:00:01.123456+01:00 host a: 1 b",
        "host a: 1 b",
        "2026-12-23T17:00:01+0100 host a: 1 b",
    ),
    (
        "journal",
        "kernel-timestamp",
        SYSLOG + "host kernel: [    1.5] BAR 0 [    2.5] x",
        "host kernel: BAR 0 [    2.5] x",
        SYSLOG + "host kernel: [    1.6] BAR 0 [    2.5] x",
    ),
    (
        "journal",
        "process-id",
        SYSLOG + "host sshd[812]: closed [813]: x",
        "host sshd[<PID>]: closed [813]: x",
        SYSLOG + "host sshd[99]: closed [813]: x",
    ),
    *(
        (profile, rule, start + line, key_start + key, start + other)
        for profile, start, key_start in (
            ("dmesg", "[    1.5] ", ""),
            ("journal", SYSLOG + "host kernel: ", "host kernel: "),
        )
        for rule, line, key, other in (
            (
                "cpu-mhz",
                "33 MHz bus, 1.2.3 MHz, 2400.012 MHz, 5.5 GHz",
                "33 MHz bus, 1.<N> MHz, <N> MHz, 5.5 GHz",
                "33 MHz bus, 1.2.3 MHz, 2399.5 MHz, 5.5 GHz",
            ),
            (
                "kvm-clock-offset",
                "kvm-clock: using sched offset of 34560717 cycles 7",
                "kvm-clock: using sched offset of <N> cycles 7",
                "kvm-clock: using sched offset of 9 cycles 7",
            ),
            (
                "sched-clock",
                "sched_clock: Marking stable (44, 22)->(72, -6) x",
                "sched_clock: Marking stable <N> x",
                "sched_clock: Marking stable (45, 22)->(72, -6) x",
            ),
            (
                "audit-timestamp",
                "audit: type=2000 audit(1798045201.350:17): state=1",
                "audit: type=2000 audit(<TIME>): state=1",
                "audit: type=2000 audit(1798045209.111:18): state=1",
            ),
        )
    ),
]


@pytest.mark.parametrize(("name", "rule", "line", "key", "other"), RULES)
def test_each_rule_hides_exactly_its_value_and_counts_it(
    name: str, rule: str, line: str, key: str, other: str
) -> None:
    assert comparison_key(built_in(name), line.encode()) == key
    comparison = compared(line.encode(), other.encode(), name)
    assert statuses(comparison) == [Status.MASKED]
    found = counts(comparison)
    assert {rule: 1} == {rule: count for rule, count in found.items() if count}


def test_every_built_in_rule_has_an_example() -> None:
    rules = {(name, rule.id) for name in LOG_PROFILES for rule in built_in(name).rules}
    assert {(name, rule) for name, rule, *_ in RULES} == rules


@pytest.mark.parametrize(
    ("start", "chosen"),
    [
        ("Dec 23 {h}:00:01 guest kernel: [    {h}.234567] ", "journal"),
        ("2026-12-23T{h}:00:01.123456+01:00 guest kernel: [    {h}.234567] ", "journal"),
        ("2026-12-23T{h}:00:01+0100 guest kernel: ", "journal"),
        ("2026-12-23T{h}:00:01,270481+01:00 ", "dmesg"),
        ("[Tue Dec 23 {h}:00:01 2026] ", "dmesg"),
        ("<6>[    {h}.234567][    T1] ", "dmesg"),
    ],
)
def test_a_real_log_in_other_formats_that_differs_only_in_time(start: str, chosen: str) -> None:
    lines = [line.split(b"] ", 1)[1] for line in log("baseline-1").splitlines(keepends=True)]
    left, right = (
        b"".join(start.format(h=hour).encode() + line for line in lines) for hour in (17, 18)
    )
    comparison = compared(left, right)
    assert comparison.profile.name == chosen
    assert set(statuses(comparison)) == {Status.MASKED}


@pytest.mark.parametrize(
    "line",
    [
        "2026-12-23T17:00:01,270481+01:00 x86/fpu: xstate_offset[{}]:  576",
        "2026-12-23T17:00:01+0100 x86/fpu: xstate_offset[{}]:  576",
        "Dec 23 17:00:01 kernel: IOAPIC[{}]: apic_id 0, version 17, address 0xfec00000",
        "Dec 23 17:00:01 guest kernel: IOAPIC[{}]: apic_id 0, version 17",
        "Dec 23 17:00:01 guest kernel: x86/fpu: xstate_offset[{}]:  576",
    ],
)
def test_numbers_in_kernel_messages_are_no_process_ids(line: str) -> None:
    left, right = (line.format(number).encode() for number in (2, 5))
    assert compared(left, right).is_different()


STARTS = [
    # Profile, start of the line, what of it stays in the key
    ("dmesg", "[    1.500000] ", ""),
    ("dmesg", "<6>[    1.500000][   T12] ", ""),
    ("dmesg", "[Tue Dec 23 17:00:01 2026] ", ""),
    ("dmesg", "2026-12-23T17:00:01,270481+01:00 ", ""),
    ("journal", "Dec 23 17:00:01 guest kernel: ", "guest kernel: "),
    ("journal", "2026-12-23T17:00:01.123456+01:00 guest kernel: ", "guest kernel: "),
    ("journal", "Dec 23 17:00:01 guest kernel: [    1.500000] ", "guest kernel: "),
]

MEASURED = {
    # The only values that a rule may hide in the messages of the recorded logs
    r"(tsc: Detected )[0-9.]+( MHz processor)": r"\1<N>\2",
    r"(kvm-clock: using sched offset of )[0-9]+( cycles)": r"\1<N>\2",
    r"(sched_clock: Marking stable )\([0-9]+, [0-9]+\)->\([0-9]+, -?[0-9]+\)": r"\1<N>",
    r"(audit: type=2000 audit\()[0-9.]+:1(\): state=initialized .*)": r"\1<TIME>\2",
}


@pytest.mark.parametrize(("name", "start", "kept"), STARTS)
def test_nothing_else_is_hidden_in_any_real_log_line(name: str, start: str, kept: str) -> None:
    profile = built_in(name)
    messages = {
        line.split("] ", 1)[1]
        for path in LOGS.glob("*.log")
        for line in path.read_text("utf-8").splitlines()
    }
    assert len(messages) > 500
    replaced = set()
    for message in messages:
        expected = message
        for pattern, replacement in MEASURED.items():
            if re.fullmatch(pattern, message):
                expected = re.sub(pattern, replacement, message)
                replaced.add(pattern)
        assert comparison_key(profile, f"{start}{message}\n".encode()) == f"{kept}{expected}\n"
    assert replaced == set(MEASURED)


@pytest.mark.parametrize(("name", "start", "kept"), STARTS)
@pytest.mark.parametrize(
    "message",
    [
        "[mem 0x40000000-0xafffffff] available for PCI devices",
        "[gap 0x40000000-0xafffffff] available for PCI devices",
        "[Firmware Bug]: TSC ADJUST: CPU0: -7 force to 0",
        "[drm] Initialized bochs-drm 1.0.0 for 0000:00:01.0 on minor 0",
        "page table (44, 22)->(72, -6)",
        "sched_clock: Marking unstable (44, 22)<-(72, -6)",
        "ramdisk: using offset of 4096 bytes",
        "checksum (1798045201.350:17)",
        "app: kernel: [    1.500000] text",
        "Zone ranges: 2400.012 GHz",
    ],
)
def test_similar_text_is_not_hidden(name: str, start: str, kept: str, message: str) -> None:
    assert comparison_key(built_in(name), f"{start}{message}".encode()) == kept + message


@pytest.mark.parametrize(
    "line", ["guest app: [    1.5] x", "guest sshd[812] closed", "guest a:b[12]: x", "x[1]: y"]
)
def test_similar_text_in_a_journal_is_not_hidden(line: str) -> None:
    assert comparison_key(built_in("journal"), f"{SYSLOG}{line}".encode()) == line


# --- Automatic choice -----------------------------------------------------------------------------


def test_automatic_choice_on_the_corpus() -> None:
    for name, (left, right) in real_pairs().items():
        expected = "dmesg" if name.startswith("log-") else "none"
        assert compared(left, right).profile.name == expected


@pytest.mark.parametrize(("matching", "chosen"), [(90, "dmesg"), (89, "none")])
def test_ninety_percent_of_every_file_must_match(matching: int, chosen: str) -> None:
    good = b"[    1.0] line\n" * 100
    partly = b"[    1.0] line\n" * matching + b"other\n" * (100 - matching)
    assert compared(good, partly).profile.name == chosen
    assert compared(partly, good).profile.name == chosen


@pytest.mark.parametrize(
    ("line", "chosen"),
    [
        (b"<6>[    1.234567][    T1] text", "dmesg"),
        (b"[Tue Dec 23 17:00:01 2026] text", "dmesg"),
        (b"[Di Dez 23 17:00:01 2026] text", "dmesg"),
        (b"Dec 23 17:00:01 host sshd[812]: text", "journal"),
        (b"Dez 23 17:00:01.123456 host sshd[812]: text", "journal"),
        (b"2026-12-23T17:00:01+0100 host sshd[812]: text", "journal"),
        (b"2026-12-23T17:00:01Z host sshd[812]: text", "journal"),
        (b"2026-12-23 17:00:01+01:00 host sshd[812]: text", "journal"),
        (b"PermitRootLogin no", "none"),
    ],
)
def test_known_log_formats(line: bytes, chosen: str) -> None:
    assert compared(line + b"\n", line + b"\n").profile.name == chosen


def test_empty_files_choose_nothing() -> None:
    assert compared(b"", b"").profile == built_in("none")
    assert compared(b"", b"[    1.0] line\n").profile.name == "dmesg"


# --- Keys -----------------------------------------------------------------------------------------


@given(st.text(st.characters(codec="utf-8", exclude_characters="\0\n"), max_size=30))
def test_without_rules_the_key_is_the_line(text: str) -> None:
    for ending in ("\n", "\r\n", ""):
        assert comparison_key(NONE, (text + ending).encode()) == text + ending


@pytest.mark.parametrize("name", LOG_PROFILES)
def test_no_rule_hides_a_line_ending(name: str) -> None:
    """The brief's timestamp pattern ends in an optional space, which also matches a line feed."""
    start = {"dmesg": b"[    1.0]", "journal": b"Dec 23 17:00:01 "}[name]
    keys = {comparison_key(built_in(name), start + ending) for ending in (b"\n", b"\r\n", b"")}
    assert len(keys) == 3


def test_masks_and_counters() -> None:
    comparison = compared(
        b"[    1.0] cpu 1000.1 MHz\n[    2.0] same\n[    3.0] text\n",
        b"[    1.0] cpu 1000.2 MHz\n[    2.5] same\n[    3.5] cpu 5.5 MHz\n",
        "dmesg",
    )
    assert statuses(comparison) == [Status.MASKED, Status.MASKED, Status.REMOVED, Status.ADDED]
    found = counts(comparison)
    assert (found["cpu-mhz"], found["kernel-timestamp"]) == (1, 1)


def test_a_prefix_only_counts_at_the_start() -> None:
    text = "name = 'x'\n[[prefix]]\nid = 'p'\npattern = '\\d+ '"
    profile = parse_profile(text, "x.toml")
    assert comparison_key(profile, b"5 error 5 x") == "error 5 x"
    assert comparison_key(profile, b"error 5 x") == "error 5 x"


def test_only_the_group_named_hide_is_replaced() -> None:
    profile = built_in("journal")
    line = b"Dec 23 17:00:01 guest sshd[812]: closed [813]: x\n"
    assert comparison_key(profile, line) == "guest sshd[<PID>]: closed [813]: x\n"
    kernel = b"Dec 23 17:00:01 guest kernel: x86/fpu: xstate_offset[2]:  576\n"
    assert comparison_key(profile, kernel) == "guest kernel: x86/fpu: xstate_offset[2]:  576\n"
    optional = parse_profile(
        "name = 'x'\n[[mask]]\nid = 'm'\npattern = 'a(?P<hide>\\d)?'\nreplace = 'N'", "f"
    )
    assert comparison_key(optional, b"a1 a a2\n") == "aN a aN\n"


def test_placeholder_is_taken_literally() -> None:
    profile = parse_profile(
        "name = 'x'\n[[mask]]\nid = 'm'\npattern = '\\d+'\nreplace = '\\1<N>'", "f"
    )
    assert comparison_key(profile, b"a 12 b 3\n") == "a \\1<N> b \\1<N>\n"


# --- Profile files --------------------------------------------------------------------------------

MASK = "name = 'x'\n[[mask]]\nid = 'm'\n"


def own_profiles(config: Path) -> Path:
    directory = config / "oddline" / "profiles"
    directory.mkdir(parents=True)
    return directory


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("name = 'x'\nname = 1\n", "at line 2"),
        ("", "'name' must be given"),
        ("name = 'x'\ncolour = 1", "unknown setting 'colour'"),
        (MASK + "pattern = '('\nreplace = ''", "mask rule 1 ('m'): invalid pattern"),
        (MASK + "pattern = 'a'", "mask rule 1 ('m'): 'replace' must be given"),
        (MASK + "pattern = 'a*'\nreplace = ''", "mask rule 1 ('m'): the pattern also matches"),
        (MASK + "pattern = '(?a)(?u)a'\nreplace = ''", "mask rule 1 ('m'): invalid pattern"),
        (MASK + "pattern = '[[:digit:]]+'\nreplace = ''", "mask rule 1 ('m'): invalid pattern"),
        (
            "name = 'x'\n[[prefix]]\nid = 'p'\npattern = '(?P<hide>a)'",
            "prefix rule 1 ('p'): only a mask can have a group named 'hide'",
        ),
        (MASK + "pattern = 5\nreplace = ''", "mask rule 1 ('m'): 'pattern' must be given"),
        ("name = 'x'\n[[prefix]]\npattern = 'a'", "prefix rule 1: 'id' must be given"),
        (
            "name = 'x'\n[[prefix]]\nid = 'p'\npattern = 'a'\nreplace = ''",
            "prefix rule 1: unknown setting 'replace'",
        ),
        ("name = 'x'\nmask = 1", "write each mask rule as [[mask]]"),
        ("name = 'x'\nmask = [1]", "mask rule 1: must be a table"),
        (
            MASK + "pattern = 'a'\nreplace = ''\n[[mask]]\nid = 'm'\npattern = 'b'\nreplace = ''",
            "the rule id 'm' is used more than once",
        ),
        ("name = 'x'\n[match]\nsimilarity = 2", "'similarity' must be"),
        ("name = 'x'\n[match]\nsimilarity = 0", "'similarity' must be"),
        ("name = 'x'\n[match]\nsimilarity = true", "'similarity' must be"),
        ("name = 'x'\n[match]\nmin_chars = 0", "'min_chars' must be"),
        ("name = 'x'\n[match]\nmin_chars = 1.5", "'min_chars' must be"),
        ("name = 'x'\n[match]\nmin_chars = 1001", "'min_chars' must be"),
        (
            MASK + "pattern = 'a{99999999999999999999}'\nreplace = ''",
            "rule 1 ('m'): invalid pattern",
        ),
        (
            MASK + f"pattern = '{'(' * 9000}a{')' * 9000}'\nreplace = ''",
            "rule 1 ('m'): invalid pattern",
        ),
        ("a = " + "[" * 9000, "mine.toml: "),
        ("name = 'x'\n[match]\nmin_chars = " + "9" * 5000, "mine.toml: "),
    ],
)
def test_broken_profile_is_reported_with_file_rule_and_reason(
    text: str, reason: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = own_profiles(tmp_path) / "mine.toml"
    path.write_text(text, "utf-8")
    with pytest.raises(InputError) as error:
        select("auto", [])
    assert str(path) in str(error.value)
    assert reason in str(error.value)
    # A built-in profile that is asked for by name does not depend on the user's files.
    assert select("dmesg", []).name == "dmesg"


def test_own_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    directory = own_profiles(tmp_path)
    text = "name = 'app'\n[[prefix]]\nid = 'p'\npattern = '\\d+ '\n[match]\nsimilarity = 1"
    (directory / "app.toml").write_text(text, "utf-8")
    assert compared(b"1 a\n2 b\n", b"3 a\n4 b\n").profile.name == "app"
    assert not compared(b"1 a\n2 b\n", b"3 a\n4 b\n").is_different()
    assert select("app", []).similarity == 1
    with pytest.raises(InputError, match=r"unknown profile 'other'; available: auto, none.*app"):
        select("other", [])
    for name in ("dmesg", "auto", "app"):
        (directory / "taken.toml").write_text(f"name = '{name}'", "utf-8")
        with pytest.raises(InputError, match=f"taken.toml: the name '{name}' is already taken"):
            select("auto", [])


def test_own_profile_wins_if_a_built_in_one_fits_equally_well(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    text = "name = 'app'\n[[prefix]]\nid = 'p'\npattern = '\\['"
    directory = own_profiles(tmp_path)
    # Among several own ones the first file name counts, whatever order the directory has.
    for name in ("c", "app", "z", "b"):
        (directory / f"{name}.toml").write_text(text.replace("app", name), "utf-8")
    line = b"[    1.0] a\n"
    assert compared(line, line).profile.name == "app"


def test_profiles_that_cannot_be_read_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    directory = own_profiles(tmp_path)
    (directory / "README").write_bytes(b"\xff is no profile and does not matter")
    assert select("auto", []) == NONE
    path = directory / "mine.toml"
    path.write_bytes(b"name = 'caf\xe9'")
    with pytest.raises(InputError, match=r"mine\.toml: 'utf-8' codec can't decode"):
        select("auto", [])
    path.unlink()
    path.mkdir()
    with pytest.raises(InputError, match=r"mine\.toml: .*Is a directory"):
        select("auto", [])
    path.rmdir()
    (directory / "README").unlink()
    directory.rmdir()
    directory.write_text("no directory", "ascii")
    with pytest.raises(InputError, match=r"cannot list the profiles: .*Not a directory"):
        select("auto", [])


def run(home: Path, *arguments: str, **environment: str) -> subprocess.CompletedProcess[bytes]:
    command = [sys.executable, "-m", "oddline", "diff", *arguments]
    variables = {"PATH": os.environ["PATH"], "HOME": str(home), **environment}
    return subprocess.run(command, capture_output=True, check=False, env=variables)


def test_profiles_on_the_command_line(tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("left", "right")]
    # Two different timestamps, one of them together with a different MHz value
    paths[0].write_bytes(b"[    1.0] a\n[    2.0] at 1.5 MHz\n[    3.0] b\n")
    paths[1].write_bytes(b"[    1.0] a\n[    2.1] at 1.6 MHz\n[    3.1] b\n")
    files = [str(path) for path in paths]

    automatic = run(tmp_path, "--json", *files)
    assert automatic.returncode == 0
    profile = json.loads(automatic.stdout)["profile"]
    assert profile["name"] == "dmesg"
    shown = {rule["id"]: rule["pairs_with_different_text"] for rule in profile["rules"]}
    assert (shown["kernel-timestamp"], shown["cpu-mhz"]) == ([None, 2], [None, 1])
    assert run(tmp_path, "--json", "--profile", "dmesg", *files).stdout == automatic.stdout

    for content, expected in ((b"Dec 23 17:00:01 host a: b\n", "journal"), (b"x = 1\n", "none")):
        paths[0].write_bytes(content)
        chosen = run(tmp_path, "--json", files[0], files[0])
        assert json.loads(chosen.stdout)["profile"]["name"] == expected

    paths[0].write_bytes(b"[    1.0] a\n")
    without = run(tmp_path, "--json", "--profile", "none", *files)
    assert without.returncode == 1
    assert json.loads(without.stdout)["profile"]["name"] == "none"


def test_own_profile_on_the_command_line(tmp_path: Path) -> None:
    left, right = tmp_path / "left", tmp_path / "right"
    left.write_bytes(b"x: ab1\n")
    right.write_bytes(b"x: ab22\n")
    arguments = ("--json", "--profile", "mine", str(left), str(right))
    config = tmp_path / "other"
    for directory, environment in (
        (own_profiles(tmp_path / ".config"), {}),
        (own_profiles(config), {"XDG_CONFIG_HOME": str(config)}),
    ):
        (directory / "any.toml").write_text(
            "name = 'mine'\nmatch = {similarity = 0.5, min_chars = 7}\n"
            "[[prefix]]\nid = 'p'\npattern = 'x: '\n"
            "[[mask]]\nid = 'm'\npattern = '\\d+'\nreplace = '<N>'\n",
            "utf-8",
        )
        result = run(tmp_path, *arguments, **environment)
        assert result.returncode == 0
        assert json.loads(result.stdout)["profile"] == {
            "name": "mine",
            "similarity": 0.5,
            "min_chars": 7,
            "rules": [
                {
                    "id": "p",
                    "kind": "prefix",
                    "pattern": "x: ",
                    "replace": "",
                    "pairs_with_different_text": [None, 0],
                },
                {
                    "id": "m",
                    "kind": "mask",
                    "pattern": "\\d+",
                    "replace": "<N>",
                    "pairs_with_different_text": [None, 1],
                },
            ],
        }
        (directory / "any.toml").write_text("name = ", "utf-8")
        broken = run(tmp_path, *arguments, **environment)
        assert broken.returncode == 2
        assert broken.stderr.startswith(b"oddline: profile ")


def test_without_a_home_directory_there_are_no_own_profiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> Path:
        raise RuntimeError

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(Path, "home", fail)
    assert select("auto", []) == NONE


def test_harmless_warnings_of_other_parts_stay_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window compares in a thread, and warnings are handled for the whole program at once."""
    original = re.compile

    def compile_during_a_warning(text: str) -> re.Pattern[str]:
        warnings.warn("from another thread", DeprecationWarning, stacklevel=2)
        return original(text)

    monkeypatch.setattr(re, "compile", compile_during_a_warning)
    with pytest.warns(DeprecationWarning, match="from another thread"):
        parse_profile(f"{MASK}pattern = 'a'\nreplace = ''", "x.toml")


def test_long_rows_of_digits_are_no_problem() -> None:
    """Guests write the logs. The pattern from the brief takes 13 s for 48,000 digits."""
    line = b"[    1.0] " + b"1" * 200_000
    assert comparison_key(built_in("dmesg"), line) == "1" * 200_000
    line = b"sched_clock: Marking stable (" * 20_000
    assert comparison_key(built_in("dmesg"), line) == line.decode()


def test_configs_are_compared_as_they_are() -> None:
    for base, _, new in config_triples().values():
        assert compared(base, new).profile.rules == ()
