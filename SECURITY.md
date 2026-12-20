# Security

Please report a security problem privately: use **Report a vulnerability** on this repository's
Security tab (GitHub private vulnerability reporting), not a public issue. Say what you found, how
to reproduce it and which version or commit. You will get an answer within a couple of weeks; this
is a one-person spare-time project.

What the tool trusts, so you know where a problem would matter:

- `/etc/default/adf-autoscan` is owned by root. `OUTPUT_CMD` from it is run (without a shell) as
  the service user `adfscan`.
- The data from the scanner over USB is parsed (reply headers, JPEG headers). A device that sends
  malformed data should make a scan fail, never hang the service or write outside `WORKDIR`.
- Members of the group `scanner` are trusted: they can use the scanner, hold the scan lock and
  write into `WORKDIR`. Add only users you trust with the scanned documents.
- The service runs as `adfscan` (no login, group `scanner`) under systemd with `ProtectSystem=strict`,
  `ProtectHome`, `PrivateTmp`, `NoNewPrivileges`, no capabilities and `UMask=0027`. Only `install.sh`
  runs as root.
