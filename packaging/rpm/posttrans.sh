#!/bin/sh
# RPM %posttrans scriptlet — ships in the spec as:
#   %posttrans
#   /bin/sh <<'EOF' ... (or install this file and invoke it)
#
# Verified: https://rpm-software-management.github.io/rpm/man/rpm-scriptlets.7
# $1 = number of installed instances: 1 = install, 0 = removal, >=2 = UPGRADE.
# Must exit 0 (a failure cannot roll back a completed transaction).
set -e

if [ "$1" -gt 1 ]; then
    /usr/bin/nlaze-manifest update || :
fi

exit 0
