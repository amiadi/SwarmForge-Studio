# A Samba Active Directory domain controller for testing an org's own
# sign-in (LDAP). Test only, not for production: see
# docs/deployment/test-idp.md. Runs with Docker's default capabilities
# (no --privileged, no CAP_SYS_ADMIN): the entrypoint keeps NT ACLs in the
# user.NTACL extended attribute instead of security.NTACL.
FROM ubuntu:24.04

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        samba samba-ad-dc samba-ad-provision samba-dsdb-modules samba-vfs-modules \
        winbind ldb-tools ldap-utils krb5-user ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/samba/smb.conf

COPY entrypoint.sh /usr/local/bin/samba-entrypoint
COPY ready.sh /usr/local/bin/samba-ready
RUN chmod 0755 /usr/local/bin/samba-entrypoint /usr/local/bin/samba-ready

EXPOSE 389
ENTRYPOINT ["/usr/local/bin/samba-entrypoint"]
