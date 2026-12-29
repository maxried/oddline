"""Record the kernel logs in corpus/public by booting a small Linux guest in QEMU.

Needs qemu-system-x86_64 and access to /dev/kvm. The recordings are committed, so this only has
to run again when a set of guests changes: python3 -m corpus.tools.record_logs logs

The guest is fully described here. KVM is used on purpose: unlike emulation it shows the natural
noise between two boots (measured values, reordered lines).
"""

import getpass
import hashlib
import json
import platform
import shlex
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

PUBLIC = Path(__file__).resolve().parents[1] / "public"
ALPINE = "https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/x86_64/netboot-3.25.1/"
KERNEL = ("vmlinuz-virt", "e0d2b6564c86a6979191387635e362b980ae948046dc0e4c85112064245adea2")
INITRAMFS = ("initramfs-virt", "229a8c43670fb2bebcfa8d8970cd91db64475b96ac00e7b949f6b681ff61c878")

# Replaces the init of Alpine: load the drivers, let them settle, power off.
INIT = b"""#!/bin/busybox sh
/bin/busybox mount -t devtmpfs dev /dev
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sys /sys
for module in virtio_pci virtio_blk virtio_net virtio_rng ahci; do
    /bin/busybox modprobe -q "$module"
done
/bin/busybox sleep 1
/bin/busybox poweroff -f
"""

# A named CPU model and a fixed TSC frequency keep the host CPU out of the log. The fixed clock
# keeps the rtc_cmos line stable; the audit line still shows the recording time, taken from KVM.
MACHINE = {
    "-machine": "pc-q35-11.1",
    "-cpu": "EPYC-Rome-v4,tsc-frequency=2000000000",
    "-smp": "2",
    "-m": "1024",
    "-rtc": "base=2026-01-01T00:00:00,clock=vm",
}
FIXED = (
    "-accel kvm -display none -monitor none -serial stdio -nodefaults -no-user-config -no-reboot"
)
APPEND = ["-append", "console=ttyS0 panic=-1"]
VIRTIO_BLK = {
    "-blockdev": "driver=null-co,node-name=n0,size=67108864,read-zeroes=on",
    "-device": "virtio-blk-pci,drive=n0",
}
SIX_PORTS = [
    f"pcie-root-port,id=p{n},bus=pcie.0,addr=0x3.{n},chassis={n + 1},multifunction=on"
    for n in range(6)
]
NEW_PORT = "pcie-root-port,id=new,bus=pcie.0,addr=0x2.0,chassis=20"


def options(changes: dict[str, str], *devices: str) -> list[str]:
    result = [word for option in (MACHINE | changes).items() for word in option]
    return result + [word for device in devices for word in ("-device", device)]


# Directory and name of the recording: how it differs from the unchanged guest, and its options.
GUESTS: dict[str, dict[str, tuple[str, list[str]]]] = {
    "logs": {
        "baseline-1": ("nothing", options({})),
        "baseline-2": ("nothing", options({})),
        "baseline-3": ("nothing", options({})),
        "baseline-4": ("nothing", options({})),
        "cpu-model": (
            "CPU model EPYC-Milan-v2 instead of EPYC-Rome-v4",
            options({"-cpu": "EPYC-Milan-v2,tsc-frequency=2000000000"}),
        ),
        "cpu-count": ("4 CPUs instead of 2", options({"-smp": "4"})),
        "ram": ("2048 MiB RAM instead of 1024 MiB", options({"-m": "2048"})),
        "machine-type": (
            "machine type i440fx instead of q35",
            options({"-machine": "pc-i440fx-11.1"}),
        ),
        "virtio-blk": ("additional virtio block device of 64 MiB", options(VIRTIO_BLK)),
    },
    "pcie-ports": {
        "six": ("6 additional PCIe ports", options({}, *SIX_PORTS)),
        "seven": ("7 additional PCIe ports", options({}, *SIX_PORTS, NEW_PORT)),
    },
}


def cpio_archive(name: str, content: bytes) -> bytes:
    """Return a cpio archive in newc format with one executable file."""
    out = bytearray()
    for inode, (path, mode, data) in enumerate(((name, 0o100755, content), ("TRAILER!!!", 0, b""))):
        encoded = path.encode() + b"\0"
        fields = (inode + 1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(encoded), 0)
        out += b"070701" + b"".join(b"%08X" % field for field in fields) + encoded
        out += b"\0" * (-len(out) % 4) + data
        out += b"\0" * (-len(out) % 4)
    return bytes(out)


def download(name: str, sha256: str) -> bytes:
    with urllib.request.urlopen(ALPINE + name, timeout=120) as response:
        content: bytes = response.read()
    if hashlib.sha256(content).hexdigest() != sha256:
        raise ValueError(f"checksum mismatch for {name}")
    return content


def host_secrets() -> list[str]:
    """Return strings of this computer that must not end up in a public recording."""
    cpu = [
        line.split(":", 1)[1].strip()
        for line in Path("/proc/cpuinfo").read_text("utf-8").splitlines()
        if line.startswith("model name")
    ]
    machine_id = Path("/etc/machine-id").read_text("utf-8").strip()
    return [getpass.getuser(), platform.node(), machine_id, *cpu[:1]]


def record(command: list[str]) -> bytes:
    log = subprocess.run(command, stdout=subprocess.PIPE, timeout=60, check=True).stdout
    if not log.startswith(b"[    0.000000] Linux version") or b"reboot: Power down" not in log:
        raise ValueError("the recording is incomplete")
    for secret in host_secrets():
        if secret and secret.encode().lower() in log.lower():
            raise ValueError("the recording contains details of the host")
    return log


def main(directory: str) -> None:
    version = subprocess.run(
        ["qemu-system-x86_64", "--version"], capture_output=True, text=True, check=True
    ).stdout.splitlines()[0]
    recordings = {}
    with tempfile.TemporaryDirectory() as temporary:
        kernel, initramfs = Path(temporary, "kernel"), Path(temporary, "initramfs")
        kernel.write_bytes(download(*KERNEL))
        alpine = download(*INITRAMFS)
        padding = b"\0" * (-len(alpine) % 4)
        initramfs.write_bytes(alpine + padding + cpio_archive("init", INIT))
        for name, (change, guest) in GUESTS[directory].items():
            command = ["qemu-system-x86_64", *FIXED.split(), *guest, *APPEND]
            log = record([*command, "-kernel", str(kernel), "-initrd", str(initramfs)])
            (PUBLIC / directory / f"{name}.log").write_bytes(log)
            recordings[name] = {
                "change": change,
                "command": f"{shlex.join(command)} -kernel KERNEL -initrd INITRD",
                "sha256": hashlib.sha256(log).hexdigest(),
            }
            print(f"{name}: {log.count(10)} lines")
    origin = {
        "qemu": version,
        "kernel": {"url": ALPINE + KERNEL[0], "sha256": KERNEL[1]},
        "initramfs": {"url": ALPINE + INITRAMFS[0], "sha256": INITRAMFS[1]},
        "init": "The initramfs is extended by the init script in corpus/tools/record_logs.py",
        "recordings": recordings,
    }
    (PUBLIC / directory / "origin.json").write_text(json.dumps(origin, indent=2) + "\n", "utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
