"""Access to every file group of the corpus, including the user's own files in corpus/local."""

from functools import cache

from corpus.tools import configs, generate

CORPUS = generate.CORPUS
LOGS = CORPUS / "public" / "logs"

Files = tuple[bytes, ...]


@cache
def compare_cases(seed: int = generate.DEFAULT_SEED) -> list[generate.CompareCase]:
    return generate.compare_cases(seed)


@cache
def local_groups() -> dict[str, Files]:
    result = {}
    for directory in sorted((CORPUS / "local").iterdir()):
        if directory.is_dir():
            files = sorted(path for path in directory.iterdir() if path.is_file())
            result[f"local-{directory.name}"] = tuple(path.read_bytes() for path in files)
    return result


@cache
def log(name: str) -> bytes:
    return (LOGS / f"{name}.log").read_bytes()


@cache
def config_triples() -> dict[str, tuple[bytes, bytes, bytes]]:
    """Return base, target and source by name."""
    result = {}
    for directory in [*configs.triples(), *sorted((CORPUS / "local").iterdir())]:
        paths = [directory / name for name in ("base", "target", "source")]
        if all(path.is_file() for path in paths):
            base, target, source = (path.read_bytes() for path in paths)
            result[directory.name] = (base, target, source)
    return result


@cache
def real_pairs() -> dict[str, tuple[bytes, bytes]]:
    result = {}
    for name, (base, target, source) in config_triples().items():
        result[f"{name}-base-source"] = (base, source)
        result[f"{name}-target-source"] = (target, source)
    for path in sorted(LOGS.glob("*.log")):
        if path.stem != "baseline-1":
            result[f"log-{path.stem}"] = (log("baseline-1"), path.read_bytes())
    ports = LOGS.parent / "pcie-ports"
    result["log-pcie-ports"] = (
        (ports / "six.log").read_bytes(),
        (ports / "seven.log").read_bytes(),
    )
    return result


@cache
def all_pairs() -> dict[str, tuple[bytes, bytes]]:
    """Return every pair of the corpus by name, also the first two files of larger groups."""
    groups: dict[str, Files] = {
        **real_pairs(),
        **{f"special-{name}": files for name, files in generate.special_files().items()},
        **{case.name: case.files for case in compare_cases()},
        **{case.name: case.files for case in generate.retimed_cases(generate.DEFAULT_SEED)},
        **local_groups(),
    }
    return {name: (files[0], files[1]) for name, files in groups.items() if len(files) > 1}
