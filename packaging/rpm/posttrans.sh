#!/bin/sh
# RPM %posttrans scriptlet — ships in the spec as:
#   %posttrans
#   /usr/bin/nlaze-manifest update || :
#
# Verified: https://rpm-software-management.github.io/rpm/man/rpm-scriptlets.7
# $1 = number of installed instances: 1 = install, 0 = removal, >=2 = UPGRADE.
# Run on install AND upgrade: a fresh install has no manifest yet, so the
# daemon would refuse to start forever if only upgrades fired (final-pass B1).
# Must exit 0 (a failure cannot roll back a completed transaction).
set -e

if [ "$1" -ge 1 ]; then
    /usr/bin/nlaze-manifest update || :
fi

exit 0
