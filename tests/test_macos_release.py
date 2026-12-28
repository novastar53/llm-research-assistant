import hashlib
import plistlib
from pathlib import Path

import pytest


@pytest.fixture
def verify(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "macos"))
    from verify_release import verify_release

    for arch in ("arm64", "x86_64"):
        image = tmp_path / f"Research-Explorer-{arch}.dmg"
        image.write_bytes(arch.encode())
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        image.with_suffix(".dmg.sha256").write_text(f"{digest}  {image.name}\n")

    def check(tag=None, version="0.1.0"):
        plist = tmp_path / "Info.plist"
        plist.write_bytes(plistlib.dumps({"CFBundleShortVersionString": version}))
        return verify_release(plist, tmp_path, tag)

    return check


def test_release_preview_and_exact_tag(verify):
    assert verify() == "v0.1.0"
    assert verify("v1.10.0", "1.10.0") == "v1.10.0"
    for tag in ("0.1.0", "v0.1.1", "v0.1.0-rc"):
        with pytest.raises(ValueError, match="does not match"):
            verify(tag)


@pytest.mark.parametrize("version", ["1.0", "01.0.0", "0.1.0-rc", "1.0.0+1", "1.-1.0"])
def test_invalid_release_version(verify, version):
    with pytest.raises(ValueError, match="Invalid stable"):
        verify(version=version)


@pytest.mark.parametrize("arch", ["arm64", "x86_64"])
def test_release_requires_each_image_and_its_own_checksum(verify, tmp_path, arch):
    image = tmp_path / f"Research-Explorer-{arch}.dmg"
    checksum = image.with_suffix(".dmg.sha256")
    original = checksum.read_text()
    checksum.write_text(original.replace(image.name, "other.dmg"))
    with pytest.raises(ValueError, match="Invalid checksum"):
        verify()
    checksum.write_text(original)
    image.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Invalid checksum"):
        verify()
    image.unlink()
    with pytest.raises(ValueError, match="Missing or empty"):
        verify()
