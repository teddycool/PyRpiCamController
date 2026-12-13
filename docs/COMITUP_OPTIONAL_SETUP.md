# ComitUp Optional Setup (WiFi Onboarding)

ComitUp is **disabled by default** in current installs.

Default mode is PoE/wired-first deployment, where ComitUp services are disabled and masked by the installer.

## When to Enable ComitUp

Use ComitUp only when devices must be provisioned primarily over WiFi and may boot without Ethernet/PoE network access.

## Enable During Install

Run installer with:

```bash
python3 tools/install-all-optimized.py --enable-comitup
```

Without this flag, installer keeps ComitUp disabled.

## What the Installer Configures (when enabled)

- Unblocks WiFi and sets WiFi country (`SE` in current script)
- Adds upstream ComitUp apt source package
- Installs `comitup`
- Generates `/etc/comitup.conf` with AP name `<serial>-comitup`
- Adds service condition logic so ComitUp should only run when no real network is available
- Enables `NetworkManager-wait-online.service`

## Current Default (PoE/Wired)

When `--enable-comitup` is **not** used, installer runs a disable step:

- `systemctl disable --now comitup.service comitup-web.service`
- `systemctl mask comitup.service comitup-web.service`
- resets failed state and reloads systemd

This prevents the portal from taking over or flapping on PoE devices.

## Troubleshooting (if enabled)

For known diagnostics and recovery steps, see:

- `docs/COMITUP_TROUBLESHOOTING.md`

## Re-enable Later on an Existing Device

If a deployed PoE device later needs WiFi onboarding:

1. Re-run installer with `--enable-comitup`, or
2. Manually unmask/enable services and configure `/etc/comitup.conf`.

Recommended path is re-running installer to keep setup consistent.
