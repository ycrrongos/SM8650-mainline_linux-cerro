# Install Cerro Linux on another Z60 Ultra

This describes the **distributable** system build, not the maintainer's
development phone. It installs Fedora 45 (aarch64) into its own ext4 partition
and keeps Android installed; the two systems share the active A/B slot through
the project's boot/dtbo switch rules.

## What the image contains

* Fedora 45 KDE Plasma (default session) with the Cerro mainline kernel
  `7.2.0-rc5-fedora-zram` and its full module set.
* **Plasma Mobile** session (`plasma-mobile`).
* **Niri** session with a default touch configuration.
* **Win10X / Windows Phone style shell** (Denial + Flutter ARM64 bundle) with
  the integrated Windows Phone pinyin keyboard.
* **Fcitx5 + Rime** (mozhao/ice dictionaries can be added later).
* **Spacebar** (Plasma Mobile SMS) and **Waydroid** (run `sudo waydroid init`
  once after first boot to fetch its images).
* Cerro userspace from the Debian bring-up: Wi-Fi/Bluetooth/cellular/audio
  units, UCM profile, haptics, USB gadget networking.
* Firmware merged from the live Debian root; per-unit calibration is excluded.

Sessions appear in the login manager (Plasma login) after the account exists.

## Requirements

* Nubia Z60 Ultra (NX721J, `cerro`), **unlocked bootloader**, 256 GB / 512 GB /
  1 TB. The installer computes the partition layout from the real GPT, so the
  same payload works on every size.
* A Linux PC with `adb`, `fastboot` and Python 3 (`tkinter` optional for the GUI).
* Android currently installed, with enough free space in `userdata` for the
  part that stays Android. Shrinking F2FS needs the bundled static
  `resize.f2fs`.

## Install with the PC tool

Download every release asset into one directory, then:

```sh
mkdir -p payload && cd payload
unzip ../cerro-installer-2026.12.zip
cp ../cerro-linux-fedora45-2026.12.part-0* rootfs/    # create rootfs/ first
cp ../cerro-boot-7.2.0-rc5-fedora-zram-haptics.img boot.img
cp ../dtbo-zero-24MiB.img dtbo-zero.img
cp ../recovery-pbrp-cerro.img recovery-pbrp.img
(cd .. && sha256sum -c SHA256SUMS)
python3 cerro_installer.py --gui
```

or non-interactively:

```sh
python3 cerro_installer.py --payload . \
    --hostname mycerro --username rong --linux-gib 200 \
    --recovery recovery-pbrp.img
```

`--linux-gib` is the size kept for Android `userdata`; the rest becomes
`cerro_linux`. Suggested: 128 on 256 GB, 200 on 512 GB/1 TB. Pass `0` when
`cerro_linux` already exists.

The tool:

1. boots the bundled recovery temporarily (`fastboot boot`, nothing is flashed
   into `recovery`);
2. optionally shrinks `userdata` and creates `cerro_linux`;
3. copies the current Android `boot`/`dtbo` pair into the inactive slot;
4. pushes the rootfs to tmpfs and extracts it to
   `cerro_linux:/fedora-kde-root`;
5. flashes `boot.img` to the active `boot` and the zero image to `dtbo`.

It never writes `debian-root`, `super`, `vendor_boot`, `init_boot`, `vbmeta`,
`recovery`, `userdata` (beyond the optional resize) or ABL/XBL, and it never
changes the active slot.

## Install with the TWRP zip

1. `adb push payload /sdcard/cerro-payload` (the parts and `SHA256SUMS`).
2. Flash `cerro-system-twrp-2026.12.zip` in OrangeFox/TWRP.
3. Flash `boot.img` and `dtbo-zero.img` with fastboot.

The zip only installs the root filesystem; creation of `cerro_linux` still
needs the PC tool's partition stage.

## First boot and accounts

`cerro-firstboot.service` runs before the display manager, sets the hostname,
creates the user with the password from the installer, adds `wheel`, `video`,
`render`, `input`, `audio` and `network`, locks the root account and disables
itself. Without a config file the fallback account is `cerro` / `cerro` and the
password must be changed at first login.

## Returning to Android

The Android boot/dtbo pair is preserved in the inactive slot. Use the
project's `tools/cerro-dualboot/host/switch-to-android.sh` (or the in-phone
"系统切换" app) with the manifest saved by the switch tool. Do not run the old
dual-slot flash scripts.

## Known limits of this build

* **Host-built, not device-tested.** The maintainer's phone was unavailable
  when this release was produced. Hashes and archive integrity were checked;
  boot and hardware behaviour have not been re-verified for this exact payload.
* SELinux is **permissive** because recovery tar extraction does not restore
  `security.selinux` labels. Tighten only after a labelling pass.
* Per-unit data is excluded: SSH host keys, Wi-Fi credentials, `machine-id`,
  logs, speaker calibration (`aw882xx_acf.bin`), camera calibration and the
  modem EFS backups. Features that need those files will need them restored
  from the individual phone.
* Waydroid needs `sudo waydroid init` once (network) before first use.
* FEX x86 emulation needs the signed FEX packages; they are already installed
  in this base, verify with `FEXBash uname -m`.
