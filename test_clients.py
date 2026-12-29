"""Exercise the standalone installer on synthetic Linux hosts, without host changes."""
import contextlib
from io import BytesIO
import json
from pathlib import Path
import runpy
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

INSTALLER = str(Path(__file__).resolve().parent / "join/install.py")


def elf(machine):
    return b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little")


AMD = "cloudflared-linux-amd64"
ARM = "cloudflared-linux-arm64"


class Clients(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stage = self.root / "root/lab/pre-cache"
        self.stage.mkdir(parents=True)
        (self.root / "var/lib").mkdir(parents=True)
        self.uid = str(uuid4())
        self.calls = []

    def prepare(self, offline=True):
        with patch.object(sys, "argv", [INSTALLER, "--prepare-clients", str(self.stage)]
                          + (["--offline"] if offline else [])), patch("os.umask"):
            runpy.run_path(INSTALLER, run_name="__main__")

    def test_no_network_fallback_or_unverified_download(self):
        with patch("urllib.request.urlopen", side_effect=lambda *a, **k: BytesIO(elf(62))) as get:
            with self.assertRaisesRegex(ValueError, "普通文件"):
                self.prepare()
            get.assert_not_called()
            with self.assertRaisesRegex(ValueError, "SHA256"):
                self.prepare(False)
            get.assert_called_once()
            self.assertFalse(list(self.stage.iterdir()))
            (self.stage / AMD).write_bytes(elf(183))
            with self.assertRaisesRegex(ValueError, "架构"):
                self.prepare(False)
            get.assert_called_once()

    def install(self, machine, members):
        def sandbox(name):
            path = Path(name)
            if path.is_relative_to(self.root):
                return path
            return self.root / path.relative_to("/") if path.is_absolute() else path

        for name, data in {
            "/etc/debian_version": "13.1", "/etc/passwd": "user:x:",
            "/etc/ssh/ssh_host_ed25519_key.pub": "ssh-ed25519 abc",
            "/root/lab/pre-cache/client": "a" * 64, "/root/lab/pre-cache/instance": self.uid,
        }.items():
            path = sandbox(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)
        with tarfile.open(self.stage / "package.tgz", "w:gz") as package:
            for name, data in members:
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                package.addfile(entry, BytesIO(data))

        def response(opener, request, timeout):
            if isinstance(request, str) and request.endswith("/package.tgz"):
                return BytesIO((self.stage / "package.tgz").read_bytes())
            self.calls.append(json.loads(request.data))
            return BytesIO(json.dumps(dict(id="c1", phase="installing", instance=self.uid)).encode())

        with contextlib.chdir(self.root), patch("pathlib.Path", sandbox), \
                patch("os.umask"), patch("os.getuid", return_value=0), \
                patch("os.uname") as uname, \
                patch("urllib.request.OpenerDirector.open", response), patch("subprocess.run"), \
                patch("subprocess.check_output", return_value=b"yes"), \
                patch.object(sys, "argv", [INSTALLER]):
            uname.return_value.machine = machine
            runpy.run_path(INSTALLER, run_name="__main__")

    def test_unsupported_before_enrollment(self):
        with self.assertRaisesRegex(SystemExit, "amd64"):
            self.install("armv7l", [])
        self.assertEqual(self.calls, [])

    def test_corruption_reports_failure_and_never_reuses_cache(self):
        old = self.stage / "cloudflared"
        old.write_bytes(b"stale")
        with self.assertRaisesRegex(ValueError, "SHA256"):
            self.install("aarch64", [(AMD, elf(62)), (ARM, elf(183))])
        self.assertEqual(old.read_bytes(), b"stale")
        self.assertEqual(self.calls[-1]["step"], "failed")
        self.assertFalse((self.stage / "completed").exists())

    def test_reject_single_legacy_binary(self):
        with self.assertRaisesRegex(ValueError, "缺少"):
            self.install("x86_64", [("cloudflared", elf(62))])
        self.assertFalse((self.stage / "cloudflared").exists())

    def test_duplicate_target(self):
        with patch("hashlib.file_digest") as digest:
            digest.return_value.hexdigest.return_value = unittest.mock.ANY
            with self.assertRaisesRegex(ValueError, "重复"):
                self.install("x86_64", [(AMD, elf(62)), ("./" + AMD, elf(62))])
        self.assertFalse((self.stage / "cloudflared").exists())

    def test_wrong_target(self):
        with self.assertRaisesRegex(ValueError, "架构"):
            self.install("x86_64", [(AMD, elf(183))])

    def test_both_targets_use_only_local_elf(self):
        for machine, code in (("aarch64", 183), ("x86_64", 62)):
            with self.subTest(machine=machine), patch("hashlib.file_digest") as digest:
                # Positive selection uses fixture headers, never real executables.
                digest.return_value.hexdigest.return_value = unittest.mock.ANY
                self.install(machine, [(AMD, elf(62)), (ARM, elf(183)), ("cube.crt", b"ca")])
                digest.assert_called_once()
                self.assertEqual((self.stage / "cloudflared").read_bytes(), elf(code))
                self.assertFalse(any(self.stage.glob("cloudflared-linux-*")))
                self.assertEqual((self.stage / "cube.crt").read_bytes(), b"ca")
                self.assertEqual(self.calls[-1]["step"], "verify")
                (self.stage / "completed").unlink()
