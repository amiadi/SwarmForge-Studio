# Key management

Stored credentials are encrypted with [Fernet](https://cryptography.io/en/latest/fernet/)
(AES-128-CBC with HMAC-SHA256) by `app/api/secrets.py`.

## Configuring keys

Keys are a ring: the first key encrypts everything new, and every key
in the ring can decrypt.

| Setting | Meaning |
| --- | --- |
| `SWARMFORGE_SECRETS_KEYS` | Comma- or newline-separated keys, primary first |
| `SWARMFORGE_SECRETS_KEYS_FILE` | Path to a file with one key per line (`#` comments allowed), used when `SWARMFORGE_SECRETS_KEYS` is unset. Suits Docker or Kubernetes secrets mounted as files |
| `SWARMFORGE_SECRETS_KEY` | The single key from Phase 4. Still supported; if set alongside the ring, it is kept as an older key |

Generate a key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

The API and the worker must have the same ring. Keys are never logged;
the tools below show a 12-character SHA-256 fingerprint instead.

### Using a secrets manager

`app.api.secrets.set_key_provider(callable)` replaces where the ring
comes from. The callable returns the keys, primary first. A deployment
can call it at startup with a function that reads from Vault, AWS
Secrets Manager or similar; no such adapter ships in this phase.

## Rotating keys

1. Generate a new key.
2. Put it first in the ring, keeping the old key after it, on both the
   API and the worker, and restart them. New values now use the new key,
   and old values still decrypt.
3. Check where things stand:
   ```bash
   python -m app.security.secrets_cli status
   ```
   It prints the key fingerprints and, for each encrypted column, how
   many values use the primary key, an older key, or none of the keys.
4. Re-encrypt everything under the new key:
   ```bash
   python -m app.security.secrets_cli rotate --dry-run
   python -m app.security.secrets_cli rotate
   ```
   The real run is recorded in the audit log as `secrets.rotate` (under
   the platform's own audit chain, `__platform__`).
5. When `status` shows nothing on an older key, remove the old key from
   the ring and restart.

`status` exits with code 1 when any value can't be decrypted with the
configured keys, so it can run as a scheduled check.

## Temporal payloads

The same ring also encrypts every payload handed to Temporal
(`app/durable/codec.py`), unless `SWARMFORGE_TEMPORAL_PAYLOAD_KEYS` gives
Temporal keys of its own (same format, primary first). Temporal keeps a
finished workflow's history for its namespace's retention period, so
after a rotation keep the old key in the ring until that period has
passed, or those histories (and the result of any run not yet read back
by the API) can no longer be decrypted. `secrets_cli rotate` does not
touch Temporal's history.

`SWARMFORGE_TEMPORAL_PAYLOAD_ENCRYPTION`: `auto` (default) encrypts when
a key is configured, `required` refuses to start the API's Temporal
client or the worker without one, `off` never encrypts.

## Suggested practice

- Rotate at least yearly, and at once if a key may have leaked or a
  person with access to it leaves.
- Keep keys out of the database host's backups, or a backup and its key
  can leak together.
- Restrict who can read the environment or the keys file of the API and
  worker containers.
