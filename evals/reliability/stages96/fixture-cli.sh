#!/bin/sh
# Offline controller tests record the CLI version but must never start a session.
[ "$#" -eq 1 ] && [ "$1" = --version ] || exit 64
echo "offline fixture"
