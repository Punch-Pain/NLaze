# NLaze package hooks: privileged post-upgrade command (`nlaze-manifest update`)

Research task: verify exactly how to run a root-owned post-upgrade command on pacman/libalpm,
dnf/RPM, and apt/deb, plus how to declare `blake3`/`ed25519` dependencies. All claims below were
verified with `webfetch` against official documentation (websearch was unavailable, HTTP 402).
Every claim carries its exact URL. Sources are also consolidated in §7.

---

## 1. pacman / libalpm

### Where the file goes
- Hooks are read from the system hook directory `/usr/share/libalpm/hooks/`, plus any extra
  directories given by `HookDir` in `/etc/pacman.conf` (default `/etc/pacman.d/hooks/`).
  "[Hooks] are read from files located in the system hook directory /usr/share/libalpm/hooks, and
  additional custom directories specified in pacman.conf(5) (the default is /etc/pacman.d/hooks).
  The file names are required to have the suffix `.hook`. Hooks are run in alphabetical order of
  their file name." — <https://man.archlinux.org/man/alpm-hooks.5>
- `HookDir = /path/to/hook/dir`: "Add directories to search for alpm hooks in addition to the
  system hook directory (/usr/share/libalpm/hooks/). The default is /etc/pacman.d/hooks. Multiple
  directories can be specified with hooks in later directories taking precedence over hooks in
  earlier directories. **NOTE**: this is an absolute path, the root path is not automatically
  prepended." — <https://man.archlinux.org/man/pacman.conf.5>
- ArchWiki confirms: "pacman can run pre- and post-transaction hooks from the
  `/usr/share/libalpm/hooks/` directory; more directories can be specified with the `HookDir`
  option in pacman.conf, which defaults to `/etc/pacman.d/hooks`. Hook file names must be suffixed
  with `.hook`. pacman hooks are not interactive." — <https://wiki.archlinux.org/title/Pacman#Hooks>
- **Recommendation:** ship the hook as part of the `nlaze` package at
  `/usr/share/libalpm/hooks/99-nlaze-manifest.hook` (system hook dir, package-owned).
  `/etc/pacman.d/hooks/` is the admin/local config dir, not a package install target.
- Overriding/disabling: "Hooks may be overridden by placing a file with the same name in a higher
  priority hook directory. Hooks may be disabled by overriding them with a symlink to `/dev/null`."
  — <https://man.archlinux.org/man/alpm-hooks.5>

### Exact `alpm-hooks(5)` syntax (upgrade-only, PostTransaction)
```
[Trigger]
Operation = Upgrade
Type = Package
Target = nlaze

[Action]
Description = Refresh NLaze integrity manifest after nlaze upgrade
When = PostTransaction
Exec = /usr/bin/nlaze-manifest update
Depends = nlaze
```
Add a second `Operation = Install` line to the same `[Trigger]` if fresh installs must also be
covered (a single `Operation = Upgrade` trigger will NOT match a fresh install — see below).

Synopsis from <https://man.archlinux.org/man/alpm-hooks.5>:
```
[Trigger] (Required, Repeatable)
Operation = Install|Upgrade|Remove (Required, Repeatable)
Type = Path|Package (Required)
Target = <Path|PkgName> (Required, Repeatable)
[Action] (Required)
Description = ... (Optional)
When = PreTransaction|PostTransaction (Required)
Exec = <Command> (Required)
Depends = <PkgName> (Optional)
AbortOnFail (Optional, PreTransaction only)
NeedsTargets (Optional)
```

### Field semantics (all verbatim from <https://man.archlinux.org/man/alpm-hooks.5>)
- `Operation = Install|Upgrade|Remove`: "Select the type of operation to match targets against.
  May be specified multiple times. **Installations are considered an upgrade if the package or
  file is already present on the system regardless of whether the new package version is actually
  greater than the currently installed version.** For Path triggers, this is true even if the file
  changes ownership from one package to another. Required."
- `Type = Path|Package`: match against transaction packages or files. `File` is a deprecated alias
  for `Path`.
- `Target = <path|package>`: "The path or package name to match against the active transaction.
  Paths refer to the files in the package archive; the installation root should **not** be
  included in the path. Shell-style glob patterns are allowed. It is possible to invert matches by
  prepending a target with an exclamation mark. May be specified multiple times, with subsequent
  matches overriding previous ones."
- `When = PreTransaction|PostTransaction`: when to run. Required.
- `Exec = <command>`: "Command to run. Command arguments are split on whitespace. Values
  containing whitespace should be enclosed in quotes." (No shell: no pipes/`&&`/redirection/globs.)
- `Depends = <package>`: "Packages that must be installed for the hook to run. May be specified
  multiple times." A hook whose `Depends` are not installed is skipped.
- `NeedsTargets`: "Causes the list of matched trigger targets to be passed to the running hook on
  *stdin*." With `Type = Package` these are package names; with `Type = Path` they are file paths.
  Because `Exec` is not a shell, you need a wrapper binary/script that reads stdin.
- `AbortOnFail`: "Causes the transaction to be aborted if the hook exits non-zero. Only applies to
  PreTransaction hooks." Therefore a failing `PostTransaction` hook cannot roll anything back.
- "PostTransaction hooks will **not** run if the transaction fails to complete for any reason."
- Multiple `[Trigger]` sections: "the hook will run if the transaction matches **any** of the
  triggers." Hooks run in alphabetical order of filename.

### Can it detect upgrade vs fresh install? YES
Because libalpm classifies a transaction on a not-yet-installed package as `Install`, and on an
already-present package as `Upgrade` (verbatim quote above). Therefore:
- `[Trigger] Operation = Upgrade / Type = Package / Target = nlaze` → fires only on
  upgrade/reinstall of `nlaze`, not on a fresh install.
- `[Trigger] Operation = Install ...` → fires only on fresh install.
- **Gotcha:** `pacman -S nlaze` when `nlaze` is already installed is a *reinstall* and is counted
  as an `Upgrade` (the quote says "regardless of whether the new package version is actually
  greater"). So "Upgrade" means "package already present", not strictly "version increased".

### Alternative (worth knowing, not recommended here)
Pacman also has package-specific `.install` scripts with `post_upgrade`: "Pacman has the ability
to store and execute a package-specific script when it installs, removes, or upgrades a package...
Note that during an upgrade operation, none of the install or remove functions will be called...
`post_upgrade` — Run after files are extracted. Two arguments are passed in this order: new
package full version string, old package full version string. To use this feature, create a file
such as `pkgname.install` ... Then use the install directive: `install=pkgname.install`."
— <https://man.archlinux.org/man/PKGBUILD.5>
This gives an exact old-version signal but runs *per package, right after file extraction*, not at
the end of the whole transaction, and has no `NeedsTargets`. ArchWiki's transaction workflow
lists install scripts at step 4.4 and "If pacman `PostTransaction` hooks that exist at the end of
the transaction apply, they are executed" at step 4.5 — <https://wiki.archlinux.org/title/Pacman#Hooks>
(anchor "What happens during package install/upgrade/removal"). For "once, after the whole
transaction", the alpm hook is the right tool.

### pacman recommendation
`When = PostTransaction`, `[Trigger] Operation = Upgrade / Type = Package / Target = nlaze`,
`Exec = /usr/bin/nlaze-manifest update`, `Depends = nlaze` (plus libs), shipped in
`/usr/share/libalpm/hooks/`. Make `nlaze-manifest update` idempotent and write the manifest to a
writable state dir (e.g. `/var/lib/nlaze/`), never under `/usr`.

---

## 2. dnf / RPM

### Correct mechanism: `%posttrans` scriptlet in the spec
<https://rpm-software-management.github.io/rpm/man/rpm-scriptlets.7> (this is where
<https://rpm-software-management.github.io/rpm/manual/scriptlet_expansion.html> redirects; the
page is `RPM-SCRIPTLETS(7)`, rpm 6.1.90, dated 2026-11-25):

- "Transaction scripts run before and after all the other package level operations (install/remove
  etc.) in a transaction. When multiple transaction scripts for a given slot are present in a
  transaction, they are executed in the order of their install/removal order within the
  transaction."
- "`%posttrans` — Executed just after an install/update/reinstall transaction on the containing
  package finishes. All files from the transaction have been installed or removed at this point."
  → **runs on install AND upgrade AND reinstall.**
- "Scripts receive one argument (`$1`), which contains the number of installed instances of the
  package when the operation on the package containing the executing script completes. RPM
  performs upgrades as two separate but related operations: install of the new version, and erase
  of the old version. This can be used to differentiate install, erase and upgrade/downgrade from
  each other: the argument is **1** on initial install, and **0** on final removal. Otherwise it's
  an upgrade/downgrade (or parallel install)."
- "Scriptlets should be designed to always return with zero exit code, as RPM cannot undo or roll
  back a transaction." Non-zero exit "will be reflected as an error in the transaction result
  code".
- Execution order for a single-package upgrade: `%posttrans` of new is step **29** of 32 (after
  "(erase old files)" step 23 and `%postun` of old step 26).
- Default interpreter is `/bin/sh` (overridable with `-p`).

Fedora Packaging Guidelines `Scriptlets.adoc` (source for
<https://docs.fedoraproject.org/en-US/packaging-guidelines/Scriptlets/>, obtained via Forgejo API
because the docs site is Anubis-protected) —
<https://forge.fedoraproject.org/api/v1/repos/packaging/guidelines/contents/guidelines/modules/ROOT/pages/Scriptlets.adoc?ref=main>:

```
|            |install |upgrade |uninstall
| `%pretrans`  | `$1 == 1` | `$1 == 2` | (N/A)
| `%pre`       | `$1 == 1` | `$1 == 2` | (N/A)
| `%post`      | `$1 == 1` | `$1 == 2` | (N/A)
| `%preun`     | (N/A)     | `$1 == 1` | `$1 == 0`
| `%postun`    | (N/A)     | `$1 == 1` | `$1 == 0`
| `%posttrans` | `$1 == 1` | `$1 == 2` | (N/A)
```
"Note that these values will vary if there are multiple versions of the same package installed...
So it is a good idea to use this construct: `if [ $1 -gt 1 ] ; then ... fi` for `%pre` and `%post`
scripts rather than checking that it equals 2." "All scriptlets MUST exit with the zero exit
status." "The scriptlets `%pretrans` and `%posttrans` are run at start and end of a transaction."
On upgrade the order is a 14-step list ending in "14. `%posttrans` of new package". "If we only
want the program in `%posttrans` to do its work once per-transaction, we may need to write out a
flag file..." — "we recommend using a subdirectory of `%{_localstatedir}/lib/rpm-state/`".

### Exact spec syntax
```
Name: nlaze
...
Requires: libblake3            # real package names: see §4
Requires: libsodium

%posttrans
if [ "$1" -gt 1 ]; then
    /usr/bin/nlaze-manifest update || :
fi
```
`$1 -gt 1` (rather than `== 2`) is the Fedora-recommended upgrade gate. The `|| :` keeps the
scriptlet at exit status 0 (rpm-scriptlets(7) + Fedora Scriptlets.adoc). `%posttrans` is listed
as a valid section in <https://rpm-software-management.github.io/rpm/man/rpm-spec.5> ("Transaction
scriptlets ... See rpm-scriptlets(7)").

Optional ordering guarantee for scriptlet-only dependencies —
<https://rpm-software-management.github.io/rpm/man/rpm-dependencies.7>:
- `Requires[(QUALIFIER[,QUALIFIER ...])]: CAPABILITY ...`
- qualifier `posttrans`: "The dependency must be present at the `%posttrans` and `%postuntrans`
  scriptlet slot. Such a dependency can only be satisfied by a provider that will be present on
  the system after the transaction finishes."
- "Transient dependencies only apply during their slot, rather than the package lifetime... To
  turn such a dependency into a lifetime dependency, `Requires(pre,postun)` can be used while
  avoiding duplicating the dependency." → use plain `Requires:` for lifetime deps;
  `Requires(posttrans):` only if you need the slot-specific ordering.

### Does dnf support transaction hooks ("libdnf hooks")? YES — but they are NOT the right tool
- **DNF4 (Python plugin API)** — <https://dnf.readthedocs.io/en/latest/api_plugins.html>:
  `dnf.Plugin` provides `pre_transaction()` ("called just before transaction execution... RPMDB is
  locked during that time"), `transaction()` ("called immediately after a successful transaction.
  Plugins that were removed or obsoleted by the transaction will not run the transaction hook"),
  and `resolved()` ("immediately after the CLI has finished resolving a transaction... inspect the
  resolved but not yet executed `Base.transaction`"). Plugins are Python classes in a module stored
  in `Conf.pluginpath`, loaded when the DNF CLI runs.
- **DNF5 / libdnf5 — "Actions Plugin"** —
  <https://dnf5.readthedocs.io/en/latest/libdnf5_plugins/actions.8.html>:
  "This plugin allows defining actions to be executed through libdnf5 callback hooks." Callbacks
  include `goal_resolved`, `pre_transaction`, `post_transaction` (plus `pre_base_setup`,
  `post_base_setup`, `repos_configured`, `repos_loaded`, `pre_add_cmdline_packages`,
  `post_add_cmdline_packages`). "The actions files are read from the
  `<libdnf5_plugins_config_dir>/actions.d/` directory. Only files with a `.actions` extension are
  read... read in lexical order." Line format:
  `callback_name:package_filter:direction:options:command`.
  - `package_filter`: glob on package NEVRA; empty = once with no package info; `*` = each matching
    package. Non-empty only for `goal_resolved`/`pre_transaction`/`post_transaction`.
  - `direction`: `in` (downgrade, install, reinstall, upgrade) / `out` (upgraded, downgraded,
    reinstalled, removed, replaced/obsoleted).
  - `options`: `enabled=1|host-only|installroot-only`, `mode=plain|json`, `raise_error=0|1`
    (default `raise_error=0`, errors logged only).
  - command substitutions include `${pkg.action}`: `I` newly installed, **`U` package installed as
    an upgrade**, `D` downgrade, `R` reinstall, `E` erased, `O` replaced, `C` changed reason.
  - "after variable substitution, any duplicate commands will be removed and each command will
    only be executed once per transaction."
  - Config dir default from <https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html>:
    `plugin_conf_dir` default `[/etc/dnf/libdnf5-plugins, /usr/share/dnf5/libdnf.plugins.conf.d]`;
    `pluginpath` default `/usr/lib64/libdnf5/plugins/`; `plugins` default `True`.
    → actions dir effectively `/etc/dnf/libdnf5-plugins/actions.d/`, `.actions` files.
  - Example line: `post_transaction:nlaze*:in:enabled=host-only:/usr/bin/nlaze-manifest update`
    (then gate on `${pkg.action}` = `U` via `mode=json`/`trans_packages`, or use a wrapper).

**Why not use them:** both DNF mechanisms are *global frontend plugins*, not package-scoped
metadata. They only fire when that specific frontend runs the transaction (not `rpm -U`, `yum`,
`zypper`, `microdnf` variant differences), DNF4 (Python) and DNF5 (libdnf5 Actions) are mutually
incompatible, a package shipping a system plugin is a packaging-policy problem, and the plugin is
removed/obsoleted by the transaction semantics. `%posttrans` travels *inside the RPM* and works
with every RPM frontend. **Use `%posttrans`.** Optionally add an Actions file as a dnf5-only
belt-and-braces upgrade-specific trigger, but it is not required and not portable.

### RPM/dnf recommendation
`%posttrans` in the spec gated by `[ "$1" -gt 1 ]`, ending `|| :`; plain `Requires:` for runtime
libs. Do NOT rely on a DNF plugin for the core behavior.

---

## 3. apt / deb

### Correct mechanism: `postinst` maintainer script
- Debian Policy §6.1: "It is possible to supply scripts as part of a package which the package
  management system will run for you when your package is installed, upgraded or removed. These
  scripts are the package metadata files `preinst`, `postinst`, `prerm` and `postrm`. They must be
  proper executable files; if they are scripts (which is recommended), they must start with the
  usual `#!` convention... For shell scripts this means that you *almost always* need to use
  `set -e`." — <https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html>
- §6.2 idempotency: "It is necessary for the error recovery procedures that the scripts be
  idempotent." §6.3: "Maintainer scripts are not guaranteed to run with a controlling terminal."
- `deb(5)`: "the `preinst`, `postinst`, `prerm` and `postrm` files are optional maintainer
  scripts" in `control.tar` — <https://manpages.debian.org/stable/dpkg-dev/deb.5.en.html>
- Debian Policy appendix: "`postinst`, `preinst`, `postrm`, `prerm` — These are executable files
  (usually scripts) which dpkg runs during installation, upgrade and removal of packages."
  — <https://www.debian.org/doc/debian-policy/ap-pkg-binarypkg.html>

### Exact paths and debhelper conventions
- Build time: `debian/nlaze.postinst` → `DEBIAN/postinst` in `control.tar`.
  `dh_installdeb(1)`: "`[package].postinst` ... These maintainer scripts are installed into the
  `DEBIAN` directory. `dh_installdeb` will perform substitution of known tokens of the pattern
  `#TOKEN#`. In generally, scripts will want to include the `#DEBHELPER#` ... The `#DEBHELPER#`
  token should be placed on its own line as it is often replaced by a multi-line shell script."
  — <https://manpages.debian.org/stable/debhelper/dh_installdeb.1.en.html>
- Runtime: `/var/lib/dpkg/info/nlaze.postinst`. Debian Reference ch02 table lists
  `/var/lib/dpkg/info/package_name.postinst` = "package script to be run after the package
  installation" — <https://www.debian.org/doc/manuals/debian-reference/ch02.en.html> (§2.5.9 /
  the "dpkg metadata files" table). `dpkg(1)` confirms `--admindir` defaults to `/var/lib/dpkg`
  and `--root=dir` sets the admin dir to `dir/var/lib/dpkg`
  — <https://manpages.debian.org/stable/dpkg/dpkg.1.en.html>.
- apt config fragments: `/etc/apt/apt.conf.d/` (`Dir::Etc::Parts`), `apt.conf(5)` FILES section
  — <https://manpages.debian.org/stable/apt/apt.conf.5.en.html>.

### `$1` semantics — IMPORTANT CORRECTION TO YOUR ASSUMPTION
`deb-postinst(5)` — <https://manpages.debian.org/stable/dpkg-dev/deb-postinst.5.en.html>:
```
postinst configure old-version          After the package was installed.
postinst triggered "trigger-name..."    After the package was triggered.
old-postinst abort-upgrade new-version  If prerm fails during upgrade ...
old-postinst abort-remove
postinst abort-deconfigure in-favour new-package new-version [ removing ... ]
postinst abort-remove in-favour new-package new-version
```
Debian Policy §6.5 and §6.7 — <https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html>:
- "`postinst` `configure` *most-recently-configured-version* — The files contained in the package
  will be unpacked. All package dependencies will at least be 'Unpacked'. If there are no circular
  dependencies involved, all package dependencies will be configured."
- §6.7: "When we configure a package ... we first update any `conffile`s and then call:
  `postinst configure most-recently-configured-version` ... If there is no most recently
  configured version `dpkg` will pass a null argument."

**So: `$1` is the ACTION (`configure`, `triggered`, `abort-upgrade`, `abort-remove`,
`abort-deconfigure`). There is NO `$1 = upgrade`.** On a successful upgrade, `$1` is still
`configure`, and `$2` is the previously configured version (non-empty). On a fresh install `$2`
is empty/null. Upgrade detection = `case "$1" in configure) if [ -n "$2" ]; then ...; fi ;; esac`.

Canonical skeleton (derived from the above + `#DEBHELPER#` convention):
```sh
#!/bin/sh
set -e
case "$1" in
    configure)
        if [ -n "$2" ]; then
            /usr/bin/nlaze-manifest update || true   # upgrade: $2 = old version
        fi
        ;;
    abort-upgrade|abort-remove|abort-deconfigure) ;;
    *)
        echo "postinst called with unknown argument \`$1'" >&2
        exit 1
        ;;
esac
#DEBHELPER#
exit 0
```
`Depends` guarantees the libs are configured first: Policy §7.2 —
<https://www.debian.org/doc/debian-policy/ch-relationships.html>: "The `Depends` field should
also be used if the `postinst` or `prerm` scripts require the depended-on package to be unpacked
or configured in order to run. In the case of `postinst configure`, the depended-on packages will
be unpacked and configured first." And "A `Depends` field takes effect *only* when a package is
to be configured... packages in an installation run are usually all unpacked first and all
configured later."

### `DPkg::Post-Invoke` in apt.conf — and why it is NOT the right choice
`apt.conf(5)` — <https://manpages.debian.org/stable/apt/apt.conf.5.en.html>:
- "`Pre-Invoke`, `Post-Invoke` — This is a list of shell commands to run before/after invoking
  dpkg(1). Like options this must be specified in list notation. The commands are invoked in order
  using `/bin/sh`; should any fail APT will abort."
- Config file order: `/etc/apt/apt.conf` main; "all files in `Dir::Etc::Parts` in alphanumeric
  ascending order which have either no or `conf` as filename extension and which only contain
  alphanumeric, hyphen (-), underscore (_) and period (.) characters. Otherwise APT will print a
  notice that it has ignored a file..." FILES: `/etc/apt/apt.conf.d/` = "APT configuration file
  fragments. Configuration Item: Dir::Etc::Parts."
- So you could ship `/etc/apt/apt.conf.d/99nlaze` containing:
  `DPkg::Post-Invoke { "/usr/bin/nlaze-manifest update || true"; };`
- `DPkg::Pre-Install-Pkgs` has a VERSION 2/3 protocol with "package action lines ... old version,
  direction of version change (`<` for upgrades...), new version, action" — but it is
  **before** invoking dpkg, not after, so it cannot be a post-upgrade hook.
- `DPkg::ConfigurePending` "If this option is set APT will call `dpkg --configure --pending`...
  This option is activated by default."

dpkg's own hooks — <https://manpages.debian.org/stable/dpkg/dpkg.1.en.html>:
- "`--pre-invoke=command` / `--post-invoke=command` — Set an invoke hook command to be run via
  `sh -c` before or after the dpkg run for the unpack, configure, install, triggers-only, remove
  and purge actions... **Note**: Front-ends might call dpkg several times per invocation, which
  might run the hooks more times than expected." "The invoke hooks are not executed when
  `--no-act` is specified, or when running as non-root without `--force-not-root`."

**Problems with `DPkg::Post-Invoke` for this use case:**
1. It fires after **every** apt→dpkg invocation, not just when `nlaze` was upgraded; no package
   identity is passed to the command. You must add your own filtering (e.g. parse
   `/var/log/dpkg.log`), which is fragile.
2. It is a **global system config file** (a conffile), not package-scoped behavior; it is not
   removed with `nlaze`, and it does not fire for a direct `dpkg -i nlaze.deb`, `dpkg --configure
   -a`, or frontends that bypass apt's dpkg path.
3. A failure makes APT abort, but dpkg has already run — no rollback, and it happens after the
   manifest should have been updated.
4. `postinst` is guaranteed to be invoked with the exact old-version argument (`$2`) for the
   package being configured, with `Depends` ordering. Debian Policy §6.2 requires idempotency, so
   re-runs are safe.

**Verdict: `postinst` is more reliable** for "run once after the nlaze package is upgraded".
`DPkg::Post-Invoke` is a system-wide apt hook with no per-package filtering — use it only for
broad, package-agnostic post-dpkg work.

### apt/deb recommendation
Ship `debian/nlaze.postinst` (via debhelper `#DEBHELPER#`) with the `configure` + non-empty `$2`
gate. Optionally also drop a `/etc/apt/apt.conf.d/99nlaze` `DPkg::Post-Invoke` as a secondary
safety net, but do not rely on it.

---

## 4. Dependencies: metadata fields and real package names

### Exact metadata fields
- **PKGBUILD `depends` (array)** — <https://man.archlinux.org/man/PKGBUILD.5>: "An array of
  packages this package depends on to run. Entries in this list should be surrounded with single
  quotes and contain at least the package name. Entries can also include a version requirement of
  the form `name<>version`, where `<>` is one of five comparisons: `>=`, `<=`, `=`, `>`, `<`."
  Example: `depends=('libblake3' 'libsodium')`.
- **RPM `Requires`** — <https://rpm-software-management.github.io/rpm/man/rpm-spec.5>:
  "`Requires[(MODIFIERS)]: CAPABILITY ...` ... Properties: b" (stored in binary packages).
  <https://rpm-software-management.github.io/rpm/man/rpm-dependencies.7> gives the full form
  `Requires[(QUALIFIER[,QUALIFIER ...])]: CAPABILITY ...`, versioned form
  `Requires: python >= 3.2`, and the `posttrans` qualifier described in §2.
  RPM "implicitly provide[s] the pathnames of the contained files", so `Requires: /usr/bin/foo`
  is also valid.
- **deb `Depends`** — <https://www.debian.org/doc/debian-policy/ch-relationships.html> §7.1/7.2:
  "In the `Depends` ... control fields of the package ... the package names listed may also
  include lists of alternative package names, separated by vertical bar (pipe) symbols `|`" and
  version clauses `<<`, `<=`, `=`, `>=`, `>>`. Example: `Depends: libc6 (>= 2.2.1), default-mta |
  mail-transport-agent`. "`Depends`: This declares an absolute dependency. A package will not be
  configured unless all of the packages listed in its `Depends` field have been correctly
  configured."

### BLAKE3 — real package names (DESIGN FLAG: uneven, mostly a C library)
- **Arch / CachyOS:** `libblake3` — Extra, 1.8.7-1, "The official C implementation of BLAKE3"
  (base package `b3sum`); also `b3sum` CLI.
  <https://archlinux.org/packages/?q=blake3>, <https://archlinux.org/packages/extra/x86_64/libblake3/>
  No official `python3-blake3` in the repos (AUR only for Python bindings).
- **Fedora:** `blake3` ("Official C implementation of the BLAKE3 cryptographic hash function"),
  related `blake3-devel` ("development files"); also `rust-blake3-devel`, `b3sum`,
  `golang-github-zeebo-blake3-devel`. Available Fedora 43/44/45/Rawhide + EPEL 8/9/10.
  <https://packages.fedoraproject.org/search?query=blake3>,
  <https://packages.fedoraproject.org/pkgs/blake3/blake3>,
  <https://packages.fedoraproject.org/pkgs/blake3/blake3-devel>
- **Debian:** source package `rust-blake3` produces binaries **`libblake3-0`**,
  **`libblake3-dev`**, **`librust-blake3-dev`**; stable 1.8.1-1, testing/unstable 1.8.2-1.
  <https://tracker.debian.org/pkg/rust-blake3>
- **Ubuntu (Debian-family cross-check):** `libblake3-0` / `libblake3-dev` appear **only from
  Ubuntu 26.04 LTS (resolute) onward** — NOT in 22.04 (jammy) or 24.04 (noble). Those older
  releases have `librust-blake3-dev` (Rust source), `golang-github-zeebo-blake3-dev` /
  `golang-lukechampine-blake3-dev` (Go), and `python3-blake3` from 26.04 onward.
  <https://packages.ubuntu.com/search?keywords=blake3>
- `packages.debian.org` and `sources.debian.org` were blocked by a bot challenge ("I Challenge
  Thee") during this research; Debian names were verified via `tracker.debian.org` (official
  Debian Package Tracker) and cross-checked with Ubuntu's Debian-derived archive.

### Ed25519 — DESIGN FLAG: there is NO standalone `libed25519` system package
Ed25519 is a *feature* of general crypto libraries or a language-level crate, never a distro
package you can `Depends:` on by that name:
- **libsodium** provides Ed25519 signatures: `crypto_sign_*`, "Algorithm details: Single-part
  signature: Ed25519", `crypto_sign_ed25519_*` helpers.
  <https://libsodium.gitbook.io/doc/public-key_cryptography/public-key_signatures.md>
- **OpenSSL** provides `EVP_PKEY_ED25519` (Ed25519/Ed448 EVP_PKEY support since 1.1.1).
  <https://www.openssl.org/docs/man1.1.1/man7/Ed25519.html>
- Real provider package names:
  - Arch: `libsodium` (Extra 1.0.22-1), `openssl` (Core 4.1.0-1), `openssl-3` (Core 3.5.9-2).
    <https://archlinux.org/packages/?q=libsodium>, <https://archlinux.org/packages/?q=openssl>
  - Fedora: `libsodium`; plus `lib25519` ("Fast X25519 encryption and Ed25519 signature
    microlibrary"), `rust-ed25519-dalek-devel`, `rust-ed25519-devel`, `rubygem-ed25519`,
    `ed25519-java`, `ghc-ed25519`, `python3-signedjson`, `libxeddsa`.
    <https://packages.fedoraproject.org/search?query=libsodium>,
    <https://packages.fedoraproject.org/search?query=ed25519>
  - Debian/Ubuntu: `libsodium23` (jammy/noble/resolute), `libsodium26` (26.10+), `libssl3`
    (jammy), `libssl3t64` (noble/resolute+).
    <https://packages.ubuntu.com/search?keywords=libsodium>,
    <https://packages.ubuntu.com/search?keywords=libssl3>

### CRITICAL DESIGN FLAG (changes the design)
If by "`blake3`" and "`ed25519`" you mean the **Rust crates** (`blake3`, `ed25519-dalek`) or the
**Python/pip packages** (`blake3`, `cryptography`/`pynacl`), then none of the three package
managers' dependency fields can express them: `depends`/`Requires`/`Depends` only reference
**distro packages**. The distro-visible equivalents are C libraries (`libblake3`,
`blake3`/`blake3-devel`, `libblake3-0`/`libblake3-dev`) and general crypto libs
(`libsodium`/`openssl`). Options:
1. Link NLaze against the C libs and depend on those (note soname/availability skew across
   distros, especially Ubuntu 22.04/24.04 lacking `libblake3-0`);
2. Vendor/static-link the crates into the NLaze binary and declare NO crypto dependency —
   most robust for a cross-distro package;
3. Ship a private copy of the Python wheel inside the package (not a `Depends`).
Also note there is no `ed25519` distro package on ANY of Arch/Fedora/Debian — that assumption
must be dropped or mapped to `libsodium`/`openssl` (C) or vendored crates.

---

## 5. Gotchas

1. **Read-only /usr / immutable systems.** The manifest must live in a writable state dir
   (`/var/lib/nlaze/`), never `/usr`. Fedora's Scriptlets.adoc recommends
   `%{_localstatedir}/lib/rpm-state/` for per-transaction state. dnf5.conf(5) documents
   `persistence=transient` on bootc systems: "When using `persistence=transient` on bootc systems,
   a transient overlay is created on `/usr`, and any changes DNF5 makes to `/usr` will be
   discarded on reboot" and `usr_drift_protected_paths` — <https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html>.
   On pacman, the `.hook` file itself under `/usr/share/libalpm/hooks/` is fine (installed at
   package build time) — it's the `Exec` command's writes that matter.
2. **Transaction ordering.** pacman: hooks run in alphabetical filename order; PostTransaction
   hooks run once at the end of the whole transaction (ArchWiki step 4.5); a single hook matches
   "any" of its `[Trigger]` sections and runs once even if multiple packages match. RPM:
   `%posttrans` of new is step 29/32 in rpm-scriptlets(7)'s order, after old files erased;
   multiple `%posttrans` in one transaction run "in the order of their install/removal order
   within the transaction". Debian: `postinst` runs at *configure* time, which may be deferred
   well after unpack (Policy §7.2 "usually all unpacked first and all configured later";
   apt.conf(5) `DPkg::ConfigurePending` on by default, `Immediate-Configure` on by default).
3. **`NeedsTargets` availability.** Documented as optional in the current alpm-hooks(5)
   (pacman 7.1.0, 2026-10-24): "Causes the list of matched trigger targets to be passed to the
   running hook on *stdin*." It is available in current Arch/CachyOS rolling; verify support if
   targeting an older/frozen libalpm. Gotchas: `Exec` is not a shell (you need a wrapper to parse
   stdin); with `Type = Package` you get package **names only** (no versions/operations);
   multiple matched packages in one transaction produce one invocation with a list, not one
   invocation per package. — <https://man.archlinux.org/man/alpm-hooks.5>
4. **`Depends` (pacman hook).** "Packages that must be installed for the hook to run" — the hook
   is *skipped* if any is missing. Only list packages guaranteed present; prefer declaring runtime
   libs in the PKGBUILD `depends` array so the resolver installs them. — <https://man.archlinux.org/man/alpm-hooks.5>, <https://man.archlinux.org/man/PKGBUILD.5>
5. **Failure semantics / idempotency.** pacman: "PostTransaction hooks will not run if the
   transaction fails to complete"; `AbortOnFail` is PreTransaction-only, so a failing
   PostTransaction hook cannot roll back (the packages are already installed). RPM: "Scriptlets
   should be designed to always return with zero exit code, as RPM cannot undo or roll back a
   transaction" → `|| :`. apt: `DPkg::Post-Invoke` "should any fail APT will abort" — but dpkg
   already ran. Debian Policy §6.2 requires postinst idempotency. All three: make
   `nlaze-manifest update` idempotent and non-fatal.
6. **Root hook triggered by a user-level install — NO privilege escalation.** Hooks/scriptlets
   inherit the package-manager process's credentials; none of the three mechanisms elevates.
   - pacman: hook dirs are root-owned system dirs; `pacman.conf(5)` `HookDir` explicitly "this is
     an absolute path, the root path is not automatically prepended" → a **root** `pacman
     --root /mnt` transaction still runs HOST hooks as root (surprise); a non-root `pacman
     --root` runs hooks as that user. Also `-U` as non-root cannot alter the system DB.
   - dnf5 Actions: `enabled=host-only` / `enabled=installroot-only` options exist precisely to
     gate host vs installroot operations — <https://dnf5.readthedocs.io/en/latest/libdnf5_plugins/actions.8.html>.
   - dpkg: `--pre-invoke`/`--post-invoke` "not executed ... when running as non-root without
     `--force-not-root`"; Debian Reference ch02: "For the package management operation which
     involves package installation or updates package metadata, you need to have root
     privilege." dpkg's `--instdir` chroots maintainer scripts into instdir.
     `DPkg::Post-Invoke` only fires when **apt** invokes dpkg, not on direct `dpkg -i`.
7. **`Exec` is not a shell (pacman).** "Command arguments are split on whitespace. Values
   containing whitespace should be enclosed in quotes." No `&&`, pipes, `>`, glob expansion.
   `%posttrans` and `postinst` ARE `/bin/sh` scripts, so they can.
8. **Reinstall counts as upgrade.** pacman `Operation = Upgrade` matches reinstalls; RPM
   `%posttrans` runs on reinstall with `$1 == 2`; Debian `postinst configure <old-version>` also
   runs on reinstall. Gate accordingly if that matters.
9. **apt.conf.d file naming.** Files in `/etc/apt/apt.conf.d/` are read in alphanumeric ascending
   order, only files with no extension or `.conf`, and only filenames containing alphanumeric,
   `-`, `_`, `.` — otherwise APT prints an ignored-file notice. Use `99nlaze` or `99-nlaze.conf`.
   — <https://manpages.debian.org/stable/apt/apt.conf.5.en.html>
10. **Global hooks are noisy.** `DPkg::Post-Invoke` / dnf plugins / `Target = *` pacman hooks fire
    on unrelated transactions; always gate on the `nlaze` package identity.

---

## 6. Contradictions / confirmations against your design assumptions

| Your assumption | Verdict |
|---|---|
| pacman alpm hook `When = PostTransaction` | **CONFIRMED.** Correct mechanism. But ship the `.hook` in `/usr/share/libalpm/hooks/` (not `/etc/pacman.d/hooks/`), use `[Trigger] Operation = Upgrade / Type = Package / Target = nlaze`, and note `Operation = Upgrade` also matches a reinstall. |
| dnf/rpm `%posttrans` | **CONFIRMED, with two caveats.** (a) It runs on install AND upgrade — you MUST gate with `$1 -gt 1` (Fedora table: `%posttrans` `$1 == 1` install, `$1 == 2` upgrade). (b) dnf DOES have transaction hooks (DNF4 Python `Plugin.transaction()`, DNF5/libdnf5 Actions `post_transaction` with `${pkg.action}` = `U`), but they are global frontend plugins, not package-owned — `%posttrans` in the spec is still the right approach. |
| apt `postinst` or `DPkg::Post-Invoke` | **PARTLY WRONG.** `$1` is NOT `configure / upgrade / abort-upgrade`: there is no `upgrade` value for `$1`. `$1` = `configure`/`triggered`/`abort-upgrade`/`abort-remove`/`abort-deconfigure`; upgrade is detected by **`$2` non-empty** (old version) while `$1 = configure`. And `DPkg::Post-Invoke` is NOT reliable: it is global, has no package filter, runs on every apt→dpkg call, and misses direct `dpkg -i`. **Use `postinst`.** |
| "declare dependencies so `blake3` and `ed25519` are installed" | **MAJOR DESIGN FLAG.** No distro ships a standalone `ed25519` package (Ed25519 is in `libsodium`/`openssl` or language crates). BLAKE3 exists as a C library with different names per distro (`libblake3` / `blake3`+`blake3-devel` / `libblake3-0`+`libblake3-dev`) and is absent from Ubuntu 22.04/24.04. If you meant Rust crates / Python pip packages, `depends`/`Requires`/`Depends` cannot express them — vendor them. |

---

## 7. Consolidated source list (exact URLs)

pacman / libalpm
1. https://man.archlinux.org/man/alpm-hooks.5
2. https://man.archlinux.org/man/pacman.conf.5
3. https://man.archlinux.org/man/PKGBUILD.5
4. https://wiki.archlinux.org/title/Pacman#Hooks
5. https://archlinux.org/packages/?q=blake3
6. https://archlinux.org/packages/extra/x86_64/libblake3/
7. https://archlinux.org/packages/?q=libsodium
8. https://archlinux.org/packages/?q=openssl

RPM / dnf
9. https://rpm-software-management.github.io/rpm/manual/scriptlet_expansion.html (redirects to #10)
10. https://rpm-software-management.github.io/rpm/man/rpm-scriptlets.7 (also `.7.html`)
11. https://rpm-software-management.github.io/rpm/man/rpm-spec.5
12. https://rpm-software-management.github.io/rpm/man/rpm-dependencies.7
13. https://docs.fedoraproject.org/en-US/packaging-guidelines/Scriptlets/ (Anubis-blocked; source below)
14. https://forge.fedoraproject.org/api/v1/repos/packaging/guidelines/contents/guidelines/modules/ROOT/pages/Scriptlets.adoc?ref=main
15. https://dnf.readthedocs.io/en/latest/api_plugins.html
16. https://dnf5.readthedocs.io/en/latest/libdnf5_plugins/actions.8.html
17. https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html
18. https://packages.fedoraproject.org/search?query=blake3
19. https://packages.fedoraproject.org/pkgs/blake3/blake3
20. https://packages.fedoraproject.org/pkgs/blake3/blake3-devel
21. https://packages.fedoraproject.org/search?query=libsodium
22. https://packages.fedoraproject.org/search?query=ed25519

apt / deb
23. https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html
24. https://www.debian.org/doc/debian-policy/ch-relationships.html
25. https://www.debian.org/doc/debian-policy/ap-pkg-binarypkg.html
26. https://manpages.debian.org/stable/dpkg-dev/deb-postinst.5.en.html
27. https://manpages.debian.org/stable/dpkg-dev/deb.5.en.html
28. https://manpages.debian.org/stable/debhelper/dh_installdeb.1.en.html
29. https://manpages.debian.org/stable/apt/apt.conf.5.en.html
30. https://manpages.debian.org/stable/dpkg/dpkg.1.en.html
31. https://www.debian.org/doc/manuals/debian-reference/ch02.en.html
32. https://tracker.debian.org/pkg/rust-blake3
33. https://packages.ubuntu.com/search?keywords=blake3
34. https://packages.ubuntu.com/search?keywords=libsodium
35. https://packages.ubuntu.com/search?keywords=libssl3

crypto providers
36. https://libsodium.gitbook.io/doc/public-key_cryptography/public-key_signatures.md
37. https://www.openssl.org/docs/man1.1.1/man7/Ed25519.html
