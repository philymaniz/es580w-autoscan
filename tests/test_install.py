# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""install.sh, run as a copy whose paths point into a temporary folder. Every command that would
change the system (apt-get, systemctl, useradd, ...) is a stand-in, so it needs no root."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# nobody but root can give files away: install(1) without -o and -g
INSTALL = """n=$#
while [ $n -gt 0 ]; do
    case $1 in -o|-g) shift 2; n=$((n - 2)) ;; *) set -- "$@" "$1"; shift; n=$((n - 1)) ;; esac
done
exec %s "$@"
"""


class Install(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.repo, self.bin, self.root = (os.path.join(self.dir, d) for d in ("repo", "bin", "root"))
        for d in ("etc/udev/rules.d", "etc/default", "etc/systemd/system", "usr/local/bin", "usr/local/lib",
                  "var/local"):
            os.makedirs(os.path.join(self.root, d))
        os.makedirs(self.bin)
        for name in ("apt-get", "getent", "groupadd", "useradd", "udevadm", "systemctl"):
            self.command(name, "exit 0\n")
        self.command("id", "echo 0\n")
        self.command("install", INSTALL % shutil.which("install"))
        shutil.copytree(os.path.join(ROOT, "adf_autoscan"), os.path.join(self.repo, "adf_autoscan"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("adf-autoscan.conf.example", "adf-autoscan.service"):
            shutil.copy(os.path.join(ROOT, name), self.repo)
        for name in ("install.sh", "adf-autoscan"):
            with open(os.path.join(ROOT, name)) as f:
                text = re.sub(r"/(etc|usr/local|var/local)/", lambda m: self.root + m.group(0), f.read())
            with open(os.path.join(self.repo, name), "w") as f:
                f.write(text)
        self.rule = os.path.join(self.root, "etc/udev/rules.d/65-adf-autoscan.rules")

    def command(self, name, text):
        with open(os.path.join(self.bin, name), "w") as f:
            f.write("#!/bin/sh\n" + text)
        os.chmod(f.name, 0o755)

    def install(self):
        done = subprocess.run(["sh", os.path.join(self.repo, "install.sh")], capture_output=True, text=True,
                              env={"PATH": self.bin + ":/usr/bin:/bin"})
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("installed; settings in", done.stdout)
        self.assertEqual(os.listdir(os.path.dirname(self.rule)), [os.path.basename(self.rule)])
        with open(self.rule) as f:
            return done.stdout, f.read()

    def test_first_install_and_an_upgrade(self):
        out, first = self.install()
        self.assertIn('ATTR{idVendor}=="04b8", ATTR{idProduct}=="017f"', first)
        self.assertNotIn("note:", out)
        self.assertEqual(self.install(), (out, first))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "usr/local/lib/adf-autoscan/adf_autoscan.old")))

    def test_an_edited_udev_rule_is_kept(self):
        _, text = self.install()
        edited = text.replace("017f", "0123")
        with open(self.rule, "w") as f:
            f.write(edited)
        out, now = self.install()
        self.assertEqual(now, edited)
        self.assertIn("note: %s is not the one of this version" % self.rule, out)


if __name__ == "__main__":
    unittest.main()
