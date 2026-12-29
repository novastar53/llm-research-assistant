"""Check the release bundle without requiring credentials or publishing anything."""

import hashlib
import plistlib
import re
import sys
from pathlib import Path


def verify_release(plist: Path, dist: Path, tag: str | None = None) -> str:
    metadata = plistlib.loads(plist.read_bytes())
    version = metadata["CFBundleShortVersionString"]
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", version):
        raise ValueError(f"Invalid stable app version {version!r}")
    expected = f"v{version}"
    if tag is not None and tag != expected:
        raise ValueError(f"Tag {tag!r} does not match the app version {expected}")
    for arch in ("arm64", "x86_64"):
        name = f"Research-Explorer-{arch}.dmg"
        image = dist / name
        if not image.is_file() or image.stat().st_size == 0:
            raise ValueError(f"Missing or empty disk image {name}")
        with image.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if (dist / f"{name}.sha256").read_bytes() != f"{digest}  {name}\n".encode():
            raise ValueError(f"Invalid checksum for {name}")
    return expected


if __name__ == "__main__":
    tag = verify_release(Path("macos/Info.plist"), Path("dist"), *sys.argv[1:])
    print(f"Verified both disk images and checksums for Research Explorer {tag}")
