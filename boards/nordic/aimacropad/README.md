# AIMacropad controller (nRF54LM20B)

Build target: `aimacropad/nrf54lm20b/cpuapp`

## Flash layout (board partition file)

| Region | Address | Content |
|---|---|---|
| MCUboot | 0x00000 (24 kB) | bootloader, enters USB loader on GPIO/boot mode/no app |
| image-1 | 0x06000 (116 kB) | USB MCUmgr firmware loader (the recovery app) |
| image-0 | 0x23000 (1832 kB) | your application |
| storage | 0x1ED000 (64 kB) | settings/NVS |

## Entering USB recovery

Hold the encoder switch (P1.03) while plugging in USB. This is checked by
MCUboot, so it works no matter what the application does, as long as MCUboot
and image-1 are intact. The loader also starts if there is no valid app.

## Keep recovery working

- Build apps for this board with sysbuild defaults. Do not set
  `SB_CONFIG_BOOTLOADER_NONE`, change the MCUboot mode, or override
  `SB_CONFIG_FIRMWARE_LOADER_IMAGE_*`.
- Never override the board partitions in an app overlay, and never write to
  0x00000-0x22FFF from application code.
- All builds must be signed with the same key that was provisioned to the
  KMU (`SB_CONFIG_BOOT_SIGNATURE_KEY_FILE`). A different key means MCUboot
  refuses the new app and loader.
- `west flash` on a sysbuild directory reflashes MCUboot, loader and app
  together. Updating over USB only replaces the app (`dfu_application.zip`).

## Flashing

First time (or to restore bootloader and loader), with a debugger on J1.
This also provisions the MCUboot key to the KMU:

    west flash -r nrfutil --erase

`--erase` is needed: it is what makes the runner provision `keyfile.json`
(MCUboot signing key) to the KMU. Without a provisioned key MCUboot cannot
verify the loader or the app and nothing shows up on USB.

After that, `west flash` updates only the app over USB (runner
`nrfutil-mcumgr`). It resets the running app into the loader through
MCUmgr (no button needed), uploads `dfu_application.zip`, and waits for the
app to come back. Bootloader and loader are skipped.

If the app is broken or has no MCUmgr, hold the encoder switch while plugging
in USB, then run `west flash`. The runner sees the loader and uploads directly.

USB IDs: app 2fe3:0a10, loader 2fe3:0a11.
