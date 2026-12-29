# Licensing

SwarmForge Studio is licensed under the GNU Affero General Public
License, version 3 only (`AGPL-3.0-only`). The full text is in
[LICENSE](LICENSE), and it is what counts; this page is a plain summary,
not legal advice.

## What you can do

| You want to | Under the AGPL |
| --- | --- |
| Run it inside your organization, unchanged or changed | Yes |
| Install and run it for your customers, and charge for it | Yes |
| Change it and let others use it over a network | Yes, if you offer those users the source of your changed version |
| Hand a copy, changed or not, to someone else | Yes, with its source and under the same license |
| Build a closed product from this code | No. That needs a commercial license |

Programs that only talk to SwarmForge through its HTTP API or webhooks
are normally separate works. A plugin that is loaded into the worker's
own process is a closer case: ask a lawyer before shipping a closed one.

## Commercial license

The plan is to also offer the same code under a commercial license, for
organizations that can't accept the AGPL's terms. The terms aren't
written yet. To ask about it, open an issue on the repository, without
confidential details.

## Earlier versions

Every version published up to and including commit `d93f416` was released
under the MIT license, and stays under it. The AGPL applies from the
commit that adds this file.

## Third-party components

The Python and web packages the project depends on keep their own
licenses (MIT, BSD, Apache-2.0, ISC, MPL-2.0, PSF-2.0 and OFL-1.1 when
this was checked in December 2026). The installer also runs separate
programs, such as Zitadel, Temporal, Postgres and Grafana, in their own
containers; each has its own license.
