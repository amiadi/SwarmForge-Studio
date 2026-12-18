#!/bin/bash
# Healthy once LDAP answers and the test users have been set up.
[ -f /run/samba/swarmforge-ready ] || exit 1
ldapsearch -x -H ldap://127.0.0.1 -b "" -s base -LLL dnsHostName >/dev/null 2>&1
