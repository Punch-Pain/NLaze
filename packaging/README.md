# Packaging (design §4, §8bis; research `docs/archived_and_to_be_deleted/package-hooks-research-2026-11-29.md`)

Every manager runs **one** root command on upgrade: `nlaze-manifest update`.
That command recomputes the BLAKE3 manifest, verifies the shipped upstream
signature, re-signs locally with the per-machine key, and bumps `generation`.
`nlazed` notices the bump, re-verifies both keys, and re-execs itself. Nothing
restarts a user session.

| manager | file | gate |
|---|---|---|
| pacman (Arch/CachyOS) | `pacman/30-nlaze-manifest.hook` → `/usr/share/libalpm/hooks/` | `Operation=Upgrade` + `Target=nlaze` + `When=PostTransaction`; `Exec` is **not** a shell |
| dnf/rpm | `rpm/posttrans.sh` → `%posttrans` in the spec | `$1 -gt 1` (1=install, ≥2=upgrade); must exit 0 |
| apt/deb | `deb/postinst` → `/var/lib/dpkg/info/nlaze.postinst` | `postinst configure` + `[ -n "$2" ]`; `#DEBHELPER#` placeholder |

## Dependencies (§8bis — static-link resolution)

`blake3` and `ed25519-dalek` are **statically linked** into the Rust binaries.
No runtime crypto library is needed; there is no standalone `ed25519` distro
package and crates cannot be expressed in `Depends`/`Requires`/`depends`.

Declare as **build** dependencies only:

| manager | field | value |
|---|---|---|
| Arch PKGBUILD | `makedepends` | `cargo`, `rust` |
| RPM spec | `BuildRequires` | `cargo`, `rust` |
| deb `debian/control` | `Build-Depends` | `cargo`, `rustc` |

Crates are pinned in `rust/*/Cargo.lock` (committed). Cargo resolves them at
package build time; CI/ops should use `cargo build --release --locked` from the
release tarball (or vendor with `cargo vendor` for offline builds).

Runtime `Depends`/`Requires`/`depends`: only the normal package set (Python,
fish, bubblewrap for the tests). No crypto packages.

## Layout

```
/usr/lib/nlaze/               root-owned, read-only
  nlaze/                      Python harness package
  nlaze-hook                  Rust thin client
  nlaze-manifest              Rust manifest tool
  models/model.safetensors    weights (spec §7)
  upstream.pub                GitHub release public key
  release.sig                 upstream signature over artifact digests
/var/lib/nlaze/               root-owned state (writable by root)
  machine.key                 0600
  machine.pub                 0444
  manifest.json               0444
$XDG_STATE_HOME/nlaze/log     per-user decision + integrity log
```

`/var/lib` rather than `/etc`: on read-only-/usr systems `/etc` can also be
immutable; `/var` is the documented writable state location.
