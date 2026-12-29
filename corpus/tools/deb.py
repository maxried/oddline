"""Read single files out of a Debian package without dpkg."""

import io
import tarfile
from collections.abc import Iterator

AR_MAGIC = b"!<arch>\n"
AR_HEADER_SIZE = 60


def ar_members(archive: bytes) -> Iterator[tuple[str, bytes]]:
    """Yield name and content of each member of an ar archive, see deb(5)."""
    if not archive.startswith(AR_MAGIC):
        raise ValueError("not an ar archive")
    offset = len(AR_MAGIC)
    while offset < len(archive):
        header = archive[offset : offset + AR_HEADER_SIZE]
        if len(header) != AR_HEADER_SIZE or header[58:60] != b"`\n":
            raise ValueError(f"damaged ar header at offset {offset}")
        size = int(header[48:58])
        start = offset + AR_HEADER_SIZE
        yield header[:16].decode("ascii").rstrip(" ").rstrip("/"), archive[start : start + size]
        offset = start + size + size % 2


def read_file(package: bytes, path: str) -> bytes:
    """Return the content of the absolute path as shipped in the package, following links."""
    for name, content in ar_members(package):
        if not name.startswith("data.tar"):
            continue
        with tarfile.open(fileobj=io.BytesIO(content), mode="r:*") as tar:
            member = tar.extractfile("." + path)
            if member is None:
                raise ValueError(f"{path} is not a regular file")
            return member.read()
    raise ValueError("package has no data archive")
