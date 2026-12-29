# Test corpus

| Directory | Content | Real data? |
|---|---|---|
| `public/configs/` | Ten config files from Debian packages, each as base, target and source | Base and source are real. The target is the base plus the edits listed in `origin.toml`, made up for this corpus |
| `public/logs/` | Nine kernel logs of a Linux guest in QEMU/KVM | Real recordings |
| `public/pcie-ports/` | Two more logs of such a guest, with six and with seven additional PCIe ports | Real recordings |
| `public/licenses/` | License texts that the `copyright` files refer to | |
| `generated/` | Cases with a known correct answer and special inputs | No. The kernel and config families start from the real files above, everything else is invented |
| `local/` | Your own files, ignored by Git | |

## Config triples

`origin.toml` names package, versions, SHA-1 at snapshot.debian.org, license and every edit with its
reason. `copyright.base` and `copyright.source` are the files from the Debian source package of the old
and of the new version. `./dev exec uv run python -m
corpus.tools.configs fetch` downloads and rebuilds everything; `verify` works offline.

`openssh`, `unattended-upgrades` and `dovecot` ship their file as a template below `/usr/share`; the
other files are conffiles of their package.

License texts: GPL-3.0 is `LICENSE` in the root directory, the others are in `public/licenses/`. The
files keep their own licenses and are not part of the installed package.

## Kernel logs

`origin.json` holds the QEMU version, the kernel and initramfs with checksums, and the exact command
for each recording. The guest runs Alpine Linux 3.25.1 (`vmlinuz-virt`, GPL-2.0-only, not included)
with a tiny init that loads a few drivers and powers off. `python3 -m corpus.tools.record_logs logs`
(or `pcie-ports`) records again; this needs QEMU and `/dev/kvm` and gives slightly different logs each time.

- `baseline-1` to `baseline-4`: the same guest four times. They show the natural noise, except that
  the clock frequency is fixed: the real one would reveal the host. So the mask for MHz values only
  has an effect in the generated cases.
- `cpu-model`, `cpu-count`, `ram`, `machine-type`, `virtio-blk`: exactly one change each.

`pcie-ports/seven` has one port more than `six`, and its address is in front of the others. So the bus
numbers and address windows of all ports move on by one, while their names stay the same.

The recordings are program output and are distributed under the license of this project. The
recorder refuses to save a log that contains the user name, host name, machine ID or CPU name of the
recording computer. Two traces remain: the BIOS version shows a Fedora 45 host, and the audit line
shows the time of the recording. There is no recording in journal format; only generated cases have it.

`similar-pairs.json` is the reference for similar lines between `baseline-1` and six other logs. Two
annotators, both the same language model with separate contexts, paired the lines by reading and agreed
on every pair. It is frozen.

## Generated cases

`./dev corpus` writes them to `generated/`. They are not committed, because the seed reproduces them
byte for byte; `generated/MANIFEST` holds the checksums and a test compares them.

- 100 comparisons of two files, 100 of three to five files, 20 that differ only in timestamps and
  measured values. `truth.json` lists which lines belong together. Its `edits` are relative to the
  base text; with three or more files that text is not one of the files.
- Log lines start like a serial console, like a console with level and thread, or like the journal.
- 100 three-way merges with the expected result and the expected conflicts
- 15 special inputs: empty files, line endings, invalid UTF-8, long lines, control characters, etc.

## Local files

Put each group of files into its own directory: `local/<name>/` with two to nine files is a
comparison; files named `base`, `target` and `source` are also used as a merge. They are for tests that need no
reference answer, from step 2 on.
