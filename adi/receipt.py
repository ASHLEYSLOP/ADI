"""The "About this image.txt" file saved next to every image: what, when, how, checksums."""

import hashlib
import os
import textwrap
import zlib

from adi import floppy
from adi.common import APP_NAME, VERSION, Status, flush_to_disk, human_size

RECEIPT_NAME = "About this image.txt"


def hash_file(path, on_bytes=None):
    md5 = hashlib.md5(usedforsecurity=False)
    sha1 = hashlib.sha1(usedforsecurity=False)
    sha256 = hashlib.sha256()
    crc = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            md5.update(chunk)
            sha1.update(chunk)
            sha256.update(chunk)
            crc = zlib.crc32(chunk, crc)
            if on_bytes:
                on_bytes(len(chunk))
    return {
        "crc32": f"{crc & 0xFFFFFFFF:08x}",
        "md5": md5.hexdigest(),
        "sha1": sha1.hexdigest(),
        "sha256": sha256.hexdigest(),
    }


def list_files(folder):
    out = []
    for dirpath, _dirs, files in os.walk(folder):
        for name in sorted(files):
            if name == RECEIPT_NAME and dirpath == folder:
                continue
            full = os.path.join(dirpath, name)
            out.append((os.path.relpath(full, folder), full))
    return sorted(out)


# Why the image is incomplete when ADI was stopped, by write_receipt's info["stopped"].
STOPPED = {
    "cancelled": "CANCELLED. You stopped ADI before it finished.",
    "gone": "CANCELLED. The disk was taken out, or the drive stopped answering, "
    "before ADI finished.",
    "error": "CANCELLED. Something went wrong before ADI finished ({error}).",
}


TIME_LIMIT = (
    "ADI spends at most {} on parts of a disk that won't read, and this disk took all "
    "of it. Everything it had read by then was kept."
)


def field(name, text):
    """A receipt line, "Name:" then `text`, wrapped to fit and lined up."""
    return textwrap.wrap(text, width=79, initial_indent=f"{name:<15}", subsequent_indent=" " * 15)


def write_receipt(folder, info, on_progress=None):
    """`info` keys: target, status, method, description, bad_bytes, started, finished,
    os, attempts (list of (title, status, note, how it ended: "", "stopped" or
    "skipped")), problem (bool), missing (what the image lacks, in words, or ""),
    decoded (for a flux image, what adi.floppy.check found, or None), access (how
    ADI got the disk to itself, in words, or ""), time_limit (how long ADI spent on parts
    that wouldn't read, in words, if that was as long as it may, or ""),
    and if ADI was stopped, stopped (a STOPPED key) and error (for "error")."""
    files = list_files(folder)
    total = sum(os.path.getsize(full) for _, full in files) or 1
    done = [0]

    def tick(n):
        done[0] += n
        if on_progress:
            on_progress(done[0] / total)

    for _, full in files:  # tools may not have flushed what they wrote
        flush_to_disk(full)
    hashed = [(rel, os.path.getsize(full), hash_file(full, tick)) for rel, full in files]
    t = info["target"]

    lines = [f"{APP_NAME} {VERSION}", ""]
    if info.get("problem"):
        lines += [
            "PROBLEM REPORT: this disk could not be read by any method.",
            "The notes below say what each method ran into.",
            "",
        ]
    disk = t.name + (f", labelled “{t.label}”" if t.label else "")
    lines.append(f"Disk:          {disk}")
    if t.size:
        lines.append(f"Size:          {t.size:,} bytes ({human_size(t.size)})")
    lines.append(f"Drive:         {t.model or 'unknown model'} ({t.id})")
    if info.get("access"):
        lines += field("Disk access:", info["access"])
    lines.append(f"Computer:      {info['os']}")
    lines.append(f"Started:       {info['started']:%Y-%m-%d %H:%M:%S}")
    lines.append(f"Finished:      {info['finished']:%Y-%m-%d %H:%M:%S}")
    if not info.get("problem"):
        lines.append(f"Made with:     {info['method']}")
        lines.append(f"Image type:    {info['description']}")
        if info.get("stopped"):
            lines += field("Result:", STOPPED[info["stopped"]].format(error=info.get("error")))
            if info["status"] == Status.COMPLETE:  # it went wrong after the whole disk was read
                lines += field("Missing:", nothing_missing(t))
            else:
                lines += field("Missing:", info.get("missing") or unread(info, t))
        elif info["status"] == Status.PARTIAL and info.get("missing"):
            lines += field("Result:", f"INCOMPLETE. {info['missing']}")
        elif info["status"] == Status.COMPLETE and t.kind == "flux" and info.get("decoded"):
            lines.append("Result:        COMPLETE. Flux was captured on every track.")
        elif info["status"] == Status.COMPLETE and t.kind == "flux":
            # A flux image is the raw magnetic signal. Nothing has turned it into sectors
            # yet, so nothing says the data on it can be read.
            lines.append("Result:        COMPLETE. Flux was captured on every track. It hasn't")
            lines.append(
                "               been decoded, so whether its data is readable isn't known."
            )
        elif info["status"] == Status.COMPLETE:
            lines.append("Result:        COMPLETE. Every part of the disk was read.")
        elif t.kind == "flux":  # nothing is filled with zeros, and how much is missing isn't known
            lines.append(
                "Result:        INCOMPLETE. The flux read stopped early, so tracks are missing."
            )
        else:
            lines.append(
                f"Result:        INCOMPLETE. About {human_size(info['bad_bytes']) or 'some'}"
                " could not be read; those parts are filled with zeros."
            )
        if info.get("time_limit"):
            lines += field("Time limit:", TIME_LIMIT.format(info["time_limit"]))
        if info.get("decoded"):
            lines += field("Decoded:", floppy.in_words(info["decoded"]))
    lines += ["", "Methods tried, in order:"]
    for i, (title, status, note, ended) in enumerate(info["attempts"], 1):
        if ended == "stopped":
            word = (
                "stopped partway" if status == Status.PARTIAL else "stopped before it read anything"
            )
        elif ended == "skipped":
            word = "skipped"
        else:
            word = {
                Status.COMPLETE: "worked",
                Status.PARTIAL: "partly worked",
                Status.FAILED: "failed",
            }[status]
        lines.append(f"  {i}. {title}: {word}" + (f" ({note})" if note else ""))
    if any(rel.startswith("Other attempts") for rel, _, _ in hashed):
        lines += [
            "",
            "“Other attempts” holds incomplete copies from methods that only partly",
            "worked. They may have parts the main image is missing.",
        ]
    lines += ["", "Files:"]
    for rel, size, h in hashed:
        lines.append(f"  {rel}")
        lines.append(f"      {size:,} bytes  CRC32 {h['crc32']}  MD5 {h['md5']}")
        lines.append(f"      SHA-1 {h['sha1']}")
        lines.append(f"      SHA-256 {h['sha256']}")
    if not hashed:
        lines.append("  (none)")
    if not info.get("problem"):
        lines += [
            "",
            "ADI never writes to the disk. Images are read-only copies of every sector,",
            "so deleted files and unused space are included.",
        ]
    lines.append("")
    path = os.path.join(folder, RECEIPT_NAME)
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines))
    flush_to_disk(path)
    return path


def nothing_missing(target):
    if target.kind == "flux":
        return "Nothing: flux was captured on every track."
    return "Nothing: every part of the disk was read."


def unread(info, target):
    """What a finished but incomplete image is missing, in words."""
    if target.kind == "flux":  # nothing is filled with zeros
        return "The flux read stopped early, so tracks are missing."
    size = human_size(info["bad_bytes"]) or "some"
    return f"About {size} could not be read; those parts are filled with zeros."
