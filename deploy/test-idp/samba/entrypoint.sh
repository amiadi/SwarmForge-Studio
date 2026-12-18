#!/bin/bash
# Samba AD test domain controller (deploy/test-idp/samba/Dockerfile).
#
# First start: provisions the domain (SAMBA_REALM, SAMBA_DOMAIN, the
# Administrator's SAMBA_ADMIN_PASSWORD) and creates the test users and
# groups in SAMBA_USERS ("login:first:last:group ..."), each with the
# password in SAMBA_PASSWORD_<LOGIN>. Later starts only bring an existing
# test user's password back in line with that setting, so a user you
# disabled or deleted (to try deprovisioning) stays that way.
set -euo pipefail

: "${SAMBA_REALM:?}" "${SAMBA_DOMAIN:?}" "${SAMBA_ADMIN_PASSWORD:?}" "${SAMBA_USERS:?}"

realm_lower="${SAMBA_REALM,,}"
mkdir -p /run/samba
rm -f /run/samba/swarmforge-ready

log() { echo "samba-test-idp: $*"; }

user_password() {
    local var="SAMBA_PASSWORD_${1^^}"
    printf '%s' "${!var:-}"
}

if [ ! -f /var/lib/samba/private/sam.ldb ]; then
    log "provisioning the test domain ${SAMBA_REALM}"
    rm -f /etc/samba/smb.conf
    samba-tool domain provision \
        --realm="${SAMBA_REALM}" \
        --domain="${SAMBA_DOMAIN}" \
        --server-role=dc \
        --dns-backend=SAMBA_INTERNAL \
        --use-rfc2307 \
        --adminpass="${SAMBA_ADMIN_PASSWORD}" \
        --option="acl_xattr:security_acl_name = user.NTACL" \
        --option="ldap server require strong auth = no"
    # Test passwords never expire.
    samba-tool domain passwordsettings set --max-pwd-age=0 >/dev/null
    first_start=1
else
    first_start=0
fi

# Simple LDAP binds over the private network (test only): make sure the
# setting is there even if smb.conf was written by an older image.
if ! grep -q "ldap server require strong auth" /etc/samba/smb.conf; then
    sed -i 's/^\[global\]$/[global]\n\tldap server require strong auth = no/' /etc/samba/smb.conf
fi
cp /var/lib/samba/private/krb5.conf /etc/krb5.conf

samba --foreground --no-process-group &
samba_pid=$!
trap 'kill -TERM "${samba_pid}" 2>/dev/null; wait "${samba_pid}"; exit 0' TERM INT

for _ in $(seq 1 120); do
    if ldapsearch -x -H ldap://127.0.0.1 -b "" -s base -LLL dnsHostName >/dev/null 2>&1; then
        break
    fi
    if ! kill -0 "${samba_pid}" 2>/dev/null; then
        log "samba stopped while starting"
        exit 1
    fi
    sleep 1
done

for entry in ${SAMBA_USERS}; do
    IFS=: read -r login first last group <<<"${entry}"
    password="$(user_password "${login}")"
    if [ -z "${password}" ]; then
        log "no password for ${login}; skipped"
        continue
    fi
    if [ "${first_start}" = 1 ]; then
        samba-tool group show "${group}" >/dev/null 2>&1 \
            || samba-tool group add "${group}" >/dev/null
        if ! samba-tool user show "${login}" >/dev/null 2>&1; then
            samba-tool user create "${login}" "${password}" \
                --given-name="${first}" --surname="${last}" \
                --mail-address="${login}@${realm_lower}" \
                --use-username-as-cn >/dev/null
            log "created ${login}"
        fi
        samba-tool group addmembers "${group}" "${login}" >/dev/null 2>&1 || true
    elif samba-tool user show "${login}" >/dev/null 2>&1; then
        if ! ldapwhoami -x -H ldap://127.0.0.1 -D "${login}@${realm_lower}" \
            -w "${password}" >/dev/null 2>&1; then
            if samba-tool user setpassword "${login}" --newpassword="${password}" >/dev/null; then
                log "set ${login}'s password from the settings"
            else
                log "couldn't set ${login}'s password"
            fi
        fi
    fi
done

touch /run/samba/swarmforge-ready
log "ready: ldap://$(hostname):389, base DN DC=${realm_lower//./,DC=}"
wait "${samba_pid}"
