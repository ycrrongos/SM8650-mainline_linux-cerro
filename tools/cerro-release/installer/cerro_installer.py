#!/usr/bin/env python3
"""Cerro (Nubia Z60 Ultra) Linux system installer — host side.

Flashing a prepared Fedora rootfs onto a cerro phone that already has an
unlocked bootloader. It follows the same rules as the project's proven
Android/Linux switch tooling:

  * never touches debian-root, super, vendor_boot, vbmeta, recovery or ABL;
  * keeps the Android boot/dtbo pair in the inactive slot before the active
    slot is replaced, so switching back stays possible;
  * zero-fills the active dtbo (a non-empty Android dtbo makes ABL refuse the
    mainline kernel);
  * writes only the active slot's boot/dtbo.

Two stages are needed because shrinking userdata requires it to be unmounted,
which also hides anything stored on /sdcard:

  stage 1 (recovery): optionally shrink userdata and create cerro_linux
  stage 2 (recovery): push the payload to tmpfs, extract it, then flash boot

Usage:
  python3 cerro_installer.py --payload ./payload --hostname cerro \\
      --username rong --linux-gib 200
  python3 cerro_installer.py --gui
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ADB = shutil.which("adb") or "adb"
FASTBOOT = shutil.which("fastboot") or "fastboot"


class InstallError(RuntimeError):
    pass


def log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def run(cmd, timeout=None, check=True, capture=True):
    log("$ " + " ".join(str(c) for c in cmd))
    try:
        p = subprocess.run(cmd, timeout=timeout, text=True,
                           stdout=subprocess.PIPE if capture else None,
                           stderr=subprocess.STDOUT if capture else None)
    except FileNotFoundError as exc:
        raise InstallError(f"missing command: {cmd[0]}") from exc
    out = p.stdout or ""
    if capture and out.strip():
        print(out.rstrip())
    if check and p.returncode != 0:
        raise InstallError(f"command failed ({p.returncode}): {' '.join(map(str, cmd))}")
    return out


def adb(*args, timeout=600, check=True):
    return run([ADB, *args], timeout=timeout, check=check)


def fastboot(*args, timeout=600, check=True):
    return run([FASTBOOT, *args], timeout=timeout, check=check)


def wait_for(kind: str, timeout: int) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        out = adb("devices") if kind == "adb" else fastboot("devices")
        for line in out.splitlines():
            fields = line.split()
            if not fields:
                continue
            if kind == "adb" and len(fields) >= 2 and fields[1] in ("device", "recovery"):
                return True
            if kind == "fastboot" and len(fields) >= 2 and fields[1] == "fastboot":
                return True
        time.sleep(2)
    return False


def password_hash(password: str) -> str | None:
    """SHA-512 crypt via openssl; None when unavailable (plain password then)."""
    openssl = shutil.which("openssl")
    if not openssl or not password:
        return None
    salt = os.urandom(8).hex()
    p = subprocess.run([openssl, "passwd", "-6", "-salt", salt, password],
                       text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    value = p.stdout.strip()
    return value if p.returncode == 0 and value.startswith("$6$") else None


class Installer:
    def __init__(self, payload: Path, hostname: str, username: str,
                 password: str, linux_gib: int = 0, timezone: str = "Asia/Shanghai",
                 locale: str = "zh_CN.UTF-8", replace: bool = True,
                 recovery: Path | None = None, keep_android: bool = True):
        self.payload = payload.resolve()
        self.hostname = hostname
        self.username = username
        self.password = password
        self.linux_gib = linux_gib
        self.timezone = timezone
        self.locale = locale
        self.replace = replace
        self.recovery = recovery
        self.keep_android = keep_android

    # ---------- checks ----------
    def check_payload(self) -> None:
        need = ["rootfs", "firstboot/cerro-firstboot.sh",
                "firstboot/cerro-firstboot.service", "on-device-install.sh",
                "on-device-partition.sh"]
        for name in need:
            if not (self.payload / name).exists():
                raise InstallError(f"payload incomplete: missing {name}")
        parts = sorted((self.payload / "rootfs").glob("part-*"))
        if not parts:
            raise InstallError("payload has no rootfs parts")
        if not (self.payload / "SHA256SUMS").exists():
            log("no payload SHA256SUMS; the installer will generate one")
        total = sum(p.stat().st_size for p in parts)
        log(f"payload: {len(parts)} parts, {total / 2**30:.2f} GiB compressed")

    def check_host_slot(self) -> str:
        out = fastboot("getvar", "current-slot", check=False)
        for line in out.splitlines():
            if "current-slot" in line:
                slot = line.split(":")[-1].strip()
                if slot in ("a", "b"):
                    log(f"active slot: {slot}")
                    return slot
        raise InstallError("cannot read current-slot from fastboot")

    # ---------- recovery ----------
    def boot_recovery(self) -> None:
        if wait_for("adb", 1):
            out = adb("shell", "getprop", "ro.twrp.boot", check=False)
            if out.strip():
                log("phone is already in recovery")
                return
        if not wait_for("fastboot", 120):
            raise InstallError("phone not in fastboot; reboot to bootloader and retry")
        if self.recovery:
            log(f"temporarily booting recovery {self.recovery}")
            fastboot("boot", str(self.recovery), timeout=300)
        if not wait_for("adb", 180):
            raise InstallError("recovery adb did not come up")
        adb("root", check=False)
        time.sleep(3)
        uid = adb("shell", "id", check=False).strip()
        if "uid=0" not in uid:
            raise InstallError("recovery has no root adb; refusing to write partitions")
        log("recovery root adb ready")

    def reboot_recovery(self) -> None:
        adb("reboot", "recovery", check=False)
        time.sleep(5)
        if not wait_for("adb", 180):
            raise InstallError("recovery did not come back after reboot")

    # ---------- stage 1 ----------
    def stage_partition(self) -> None:
        if self.linux_gib <= 0:
            log("partition stage skipped (linux_gib=0)")
            return
        probe = adb("shell",
                    "test -e /dev/block/by-name/cerro_linux && echo yes || echo no")
        if "yes" in probe:
            log("cerro_linux already exists; no repartition")
            return
        script = self.payload / "on-device-partition.sh"
        if not script.exists():
            raise InstallError("payload is missing on-device-partition.sh")
        adb("push", str(script), "/tmp/on-device-partition.sh")
        helper = self.payload / "recovery-tools" / "resize.f2fs"
        if helper.exists():
            adb("push", str(helper), "/tmp/resize.f2fs")
            adb("shell", "chmod", "755", "/tmp/resize.f2fs")
        cfg = self._write_tmp(json.dumps({"linux_gib": self.linux_gib}))
        adb("push", cfg, "/tmp/cerro-stage.json")
        log("repartitioning — this shrinks userdata")
        out = adb("shell", "sh", "/tmp/on-device-partition.sh",
                  "/tmp/cerro-stage.json", timeout=1800, check=False)
        if "REBOOT_REQUIRED" in out:
            log("partition table changed; rebooting recovery")
            self.reboot_recovery()
        elif "PARTITION_OK" not in out:
            raise InstallError("repartition failed; see log above")
        else:
            log("repartition finished")

    # ---------- stage 2 ----------
    def prepare_android_cache(self) -> None:
        if not self.keep_android:
            return
        log("keeping Android boot/dtbo in the inactive slot")
        cmd = (
            "cmdline=$(cat /proc/cmdline); "
            "slot=$(getprop ro.boot.slot_suffix 2>/dev/null); "
            "[ -n \"$slot\" ] || slot=$(echo \"$cmdline\" | tr ' ' '\\n' | "
            "sed -n 's/^androidboot.slot_suffix=//p'); "
            "[ -n \"$slot\" ] || slot=_a; "
            "case $slot in _a) other=_b;; _b) other=_a;; *) echo BADSLOT; exit 1;; esac; "
            "grep -qa cerro_boot /dev/block/by-name/boot$slot && { echo ACTIVE_IS_LINUX; exit 4; }; "
            "for p in boot dtbo; do "
            "  dd if=/dev/block/by-name/${p}${slot} of=/dev/block/by-name/${p}${other} "
            "     bs=1M 2>/dev/null || exit 2; "
            "  a=$(sha256sum /dev/block/by-name/${p}${slot} | cut -d' ' -f1); "
            "  b=$(sha256sum /dev/block/by-name/${p}${other} | cut -d' ' -f1); "
            "  [ \"$a\" = \"$b\" ] || exit 3; "
            "done; echo CACHE_OK $slot"
        )
        out = adb("shell", cmd, check=False)
        if "CACHE_OK" not in out:
            raise InstallError("could not copy Android boot/dtbo to the inactive slot "
                               f"({out.strip() or 'no output'})")

    def push_payload(self) -> None:
        parts = sorted((self.payload / "rootfs").glob("part-*"))
        log(f"pushing {len(parts)} rootfs parts to /tmp (tmpfs)")
        adb("shell", "rm", "-rf", "/tmp/cerro-payload")
        adb("shell", "mkdir", "-p", "/tmp/cerro-payload/rootfs",
            "/tmp/cerro-payload/firstboot")
        adb("push", str(self.payload / "on-device-install.sh"),
            "/tmp/cerro-payload/on-device-install.sh")
        sums = []
        for part in parts:
            digest = hashlib.sha256()
            with part.open("rb") as fh:
                for chunk in iter(lambda: fh.read(4 << 20), b""):
                    digest.update(chunk)
            sums.append(f"{digest.hexdigest()}  rootfs/{part.name}")
        adb("push", self._write_tmp("\n".join(sums) + "\n"),
            "/tmp/cerro-payload/SHA256SUMS")
        adb("push", str(self.payload / "firstboot" / "cerro-firstboot.sh"),
            "/tmp/cerro-payload/firstboot/cerro-firstboot.sh")
        adb("push", str(self.payload / "firstboot" / "cerro-firstboot.service"),
            "/tmp/cerro-payload/firstboot/cerro-firstboot.service")
        for part in parts:
            log(f"push {part.name} ({part.stat().st_size / 2**30:.2f} GiB)")
            adb("push", str(part), f"/tmp/cerro-payload/rootfs/{part.name}",
                timeout=3600)
        adb("push", self._write_tmp(json.dumps(self.config())),
            "/tmp/cerro-payload/config.json")
        free = adb("shell", "df", "-m", "/tmp", check=False)
        log(f"/tmp free space:\n{free.strip()}")

    def config(self) -> dict:
        cfg = {
            "hostname": self.hostname,
            "username": self.username,
            "timezone": self.timezone,
            "locale": self.locale,
            "linux_gib": 0,
            "replace_existing": bool(self.replace),
        }
        digest = password_hash(self.password)
        if digest:
            cfg["password_hash"] = digest
        elif self.password:
            cfg["password"] = self.password
        return cfg

    def run_install(self) -> None:
        log("extracting rootfs (this can take 10-30 minutes)")
        out = adb("shell", "sh", "/tmp/cerro-payload/on-device-install.sh",
                  "/tmp/cerro-payload", timeout=7200, check=False)
        if "INSTALL_OK" not in out:
            raise InstallError("install did not report INSTALL_OK")
        log("rootfs installed")

    # ---------- boot ----------
    def flash_boot(self, slot: str) -> None:
        boot = self.payload / "boot.img"
        dtbo = self.payload / "dtbo-zero.img"
        if not boot.exists() or not dtbo.exists():
            raise InstallError("payload is missing boot.img or dtbo-zero.img")
        log(f"flashing boot_{slot} and zero dtbo_{slot}")
        fastboot("-s", *self._serial(), "flash", f"boot_{slot}", str(boot), timeout=600)
        fastboot("-s", *self._serial(), "flash", f"dtbo_{slot}", str(dtbo), timeout=600)

    def _serial(self):
        out = fastboot("devices")
        for line in out.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[1] == "fastboot":
                return [fields[0]]
        return []

    def _write_tmp(self, text: str) -> str:
        fd, path = tempfile.mkstemp(prefix="cerro-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    # ---------- flow ----------
    def run(self) -> None:
        self.check_payload()
        self.boot_recovery()
        self.stage_partition()
        self.push_payload()
        self.prepare_android_cache()
        self.run_install()
        adb("reboot", "bootloader", check=False)
        if not wait_for("fastboot", 180):
            raise InstallError("phone did not return to fastboot")
        slot = self.check_host_slot()
        self.flash_boot(slot)
        fastboot("reboot", check=False)
        log("done: first boot will create the user and set the hostname")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--payload", type=Path, default=Path("payload"))
    ap.add_argument("--hostname", default="cerro")
    ap.add_argument("--username", default="cerro")
    ap.add_argument("--password", default="")
    ap.add_argument("--linux-gib", type=int, default=0,
                    help="shrink userdata to this size and create cerro_linux (0 = keep GPT)")
    ap.add_argument("--timezone", default="Asia/Shanghai")
    ap.add_argument("--locale", default="zh_CN.UTF-8")
    ap.add_argument("--recovery", type=Path, default=None,
                    help="recovery image to fastboot boot before installing")
    ap.add_argument("--no-keep-android", action="store_true",
                    help="do not preserve the Android boot/dtbo pair in the inactive slot")
    ap.add_argument("--gui", action="store_true")
    args = ap.parse_args()
    if args.gui:
        return gui(args)
    inst = Installer(args.payload, args.hostname, args.username, args.password,
                     args.linux_gib, args.timezone, args.locale,
                     recovery=args.recovery,
                     keep_android=not args.no_keep_android)
    try:
        inst.run()
    except InstallError as exc:
        log(f"ERROR: {exc}")
        return 1
    return 0


def gui(args) -> int:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    root = tk.Tk()
    root.title("Cerro Linux 刷入工具")
    root.geometry("760x560")
    form = ttk.Frame(root, padding=12)
    form.pack(fill="x")

    def row(r, label, widget):
        ttk.Label(form, text=label).grid(row=r, column=0, sticky="w", pady=4)
        widget.grid(row=r, column=1, sticky="ew", pady=4)
        form.columnconfigure(1, weight=1)

    payload_var = tk.StringVar(value=str(args.payload))
    row(0, "系统包目录", ttk.Entry(form, textvariable=payload_var))
    host_var = tk.StringVar(value="cerro")
    row(1, "设备名称 (hostname)", ttk.Entry(form, textvariable=host_var))
    user_var = tk.StringVar(value="rong")
    row(2, "用户名", ttk.Entry(form, textvariable=user_var))
    pass_var = tk.StringVar()
    row(3, "密码", ttk.Entry(form, textvariable=pass_var, show="*"))
    gib_var = tk.StringVar(value="200")
    row(4, "Android 数据分区大小 (GiB，留空=不改分区)",
        ttk.Combobox(form, textvariable=gib_var, values=("64", "128", "200", "256", "")))

    logbox = tk.Text(root, height=18)
    logbox.pack(fill="both", expand=True, padx=12, pady=8)

    def emit(line: str):
        logbox.insert("end", line + "\n")
        logbox.see("end")
        root.update_idletasks()

    def start():
        import builtins
        builtins.print = lambda *a, **k: emit(" ".join(str(x) for x in a))
        try:
            gib = int(gib_var.get()) if gib_var.get().strip() else 0
            inst = Installer(Path(payload_var.get()), host_var.get().strip(),
                             user_var.get().strip(), pass_var.get(), gib,
                             args.timezone, args.locale,
                             recovery=args.recovery,
                             keep_android=not args.no_keep_android)
            inst.run()
            emit("完成。首次启动会创建用户并设置主机名。")
        except Exception as exc:  # noqa: BLE001 - GUI boundary
            emit(f"错误: {exc}")
            messagebox.showerror("Cerro", str(exc))

    ttk.Button(root, text="开始刷入", command=lambda: threading.Thread(target=start, daemon=True).start()).pack(pady=4)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
