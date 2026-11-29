"""TDD for §9.4: package hook scripts must encode the verified exact gates."""
from __future__ import annotations

from pathlib import Path

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"


def test_pacman_hook_covers_install_and_upgrade():
    t = (PACKAGING / "pacman" / "30-nlaze-manifest.hook").read_text()
    lines = [ln for ln in t.splitlines() if not ln.strip().startswith("#")]
    assert "Operation = Install" in lines   # fresh install must create the manifest (B1)
    assert "Operation = Upgrade" in lines
    assert "Type = Package" in lines
    assert "Target = nlaze" in lines
    assert "When = PostTransaction" in lines
    assert "Exec = /usr/bin/nlaze-manifest update" in lines


def test_rpm_posttrans_runs_on_install_and_upgrade():
    t = (PACKAGING / "rpm" / "posttrans.sh").read_text()
    assert '"$1" -ge 1' in t          # 1=install, >=2=upgrade
    assert "/usr/bin/nlaze-manifest update" in t
    assert "exit 0" in t


def test_deb_postinst_runs_on_configure_regardless_of_version_arg():
    t = (PACKAGING / "deb" / "postinst").read_text()
    lines = [ln for ln in t.splitlines() if not ln.strip().startswith("#")]
    assert any('"$1" = "configure"' in ln for ln in lines)
    assert any("/usr/bin/nlaze-manifest update" in ln for ln in lines)
    assert "#DEBHELPER#" in t
    # the old `$2` gate is gone: fresh install has an empty $2
    assert not any('-n "$2"' in ln for ln in lines)


def test_packaging_readme_documents_build_only_deps():
    t = (PACKAGING / "README.md").read_text()
    assert "makedepends" in t
    assert "BuildRequires" in t
    assert "Build-Depends" in t
    assert "statically linked" in t


def test_real_package_definitions_exist():
    assert (PACKAGING / "arch" / "PKGBUILD").exists()
    assert (PACKAGING / "rpm" / "nlaze.spec").exists()
    assert (PACKAGING / "deb" / "debian" / "control").exists()
    assert (PACKAGING / "deb" / "debian" / "rules").exists()
    assert (PACKAGING / "bin" / "nlaze").exists()


def test_deb_postinst_is_executable_mode():
    import os
    p = PACKAGING / "deb" / "postinst"
    assert os.stat(p).st_mode & 0o111, "maintainer script must be 0755"
