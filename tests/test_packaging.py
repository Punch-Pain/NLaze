"""TDD for §9.4: package hook scripts must encode the verified exact gates."""
from __future__ import annotations

from pathlib import Path

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"


def test_pacman_hook_is_upgrade_only_and_posttransaction():
    t = (PACKAGING / "pacman" / "30-nlaze-manifest.hook").read_text()
    lines = [ln for ln in t.splitlines() if not ln.strip().startswith("#")]
    assert "Operation = Upgrade" in lines
    assert "Type = Package" in lines
    assert "Target = nlaze" in lines
    assert "When = PostTransaction" in lines
    assert "Exec = /usr/bin/nlaze-manifest update" in lines
    assert not any("Operation = Install" in ln for ln in lines)


def test_rpm_posttrans_gates_on_upgrade_count():
    t = (PACKAGING / "rpm" / "posttrans.sh").read_text()
    assert '"$1" -gt 1' in t          # 1=install, >=2=upgrade
    assert "/usr/bin/nlaze-manifest update" in t
    assert "exit 0" in t


def test_deb_postinst_gates_on_old_version_arg():
    t = (PACKAGING / "deb" / "postinst").read_text()
    lines = [ln for ln in t.splitlines() if not ln.strip().startswith("#")]
    assert any('"$1" = "configure"' in ln for ln in lines)
    assert any('-n "$2"' in ln for ln in lines)  # $1 has NO 'upgrade' value
    assert any("/usr/bin/nlaze-manifest update" in ln for ln in lines)
    assert "#DEBHELPER#" in t
    assert not any("DPkg::Post-Invoke" in ln for ln in lines)


def test_packaging_readme_documents_build_only_deps():
    t = (PACKAGING / "README.md").read_text()
    assert "makedepends" in t
    assert "BuildRequires" in t
    assert "Build-Depends" in t
    assert "statically linked" in t
