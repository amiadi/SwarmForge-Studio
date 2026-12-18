# A Samba Active Directory domain controller for testing an org's own
# sign-in (LDAP). Test only, not for production: see
# docs/deployment/test-idp.md. Runs with Docker's default capabilities
# (no --privileged, no CAP_SYS_ADMIN): the entrypoint keeps NT ACLs in the
# user.NTACL extended attribute instead of security.NTACL.
# A domain controller runs as root: it serves every domain user's files and
# tickets under their own ids, which Samba doesn't support as a non-root
# user. It still gets only Docker's default capabilities, on the stack's
# private network alone. The scanner's exception for this one file is in
# .trivyignore.yaml.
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
HEALTHCHECK --interval=10s --timeout=10s --start-period=60s --retries=30 \
    CMD ["/usr/local/bin/samba-ready"]
ENTRYPOINT ["/usr/local/bin/samba-entrypoint"]
