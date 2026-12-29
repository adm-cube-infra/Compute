"""Exercise the unmodified installer and replica in an isolated fake filesystem."""

from io import BytesIO
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4


ROOT = Path(__file__).resolve().parent
INSTALLER = str(ROOT / "join/install.py")
REPLICA = str(ROOT / "ssh/replica.py")


class NodeIdentity(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.uid = str(uuid4())
        self.node = "c3"
        self.path("/var/lib").mkdir(parents=True)
        self.markers = ("/etc/cube-node-uuid", "/var/lib/cube-bindings/instance",
                        "/root/lab/pre-cache/instance")
        self.write("/etc/debian_version", "13.1")
        self.write("/etc/ssh/ssh_host_ed25519_key.pub", "ssh-ed25519 abc host")
        self.write("/etc/cube-node", self.node)
        self.write("/etc/cube-telemetry", "a" * 64)
        self.write("/root/lab/pre-cache/client", "a" * 64)

    def path(self, name):
        return self.folder / str(name).lstrip("/")

    def write(self, name, text):
        target = self.path(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n")

    def adopt(self, server_uid=None):
        def response(opener, request, timeout):
            data = json.loads(request.data)
            self.assertEqual(data, dict(id=self.node, client="a" * 64, host="ssh-ed25519 abc",
                                        op="identity", instance=self.uid))
            return BytesIO(json.dumps(dict(id=self.node,instance=server_uid or self.uid)).encode())
        with patch("pathlib.Path", self.path), patch("os.getuid", return_value=0), \
                patch("os.uname", return_value=SimpleNamespace(machine="x86_64")), \
                patch("subprocess.check_output", return_value=""), \
                patch("os.umask"), patch("os.chdir"), patch("urllib.request.OpenerDirector.open", response), \
                patch.object(sys, "argv", [INSTALLER, "--adopt", "--instance", self.uid.upper()]):
            runpy.run_path(INSTALLER, run_name="__main__")

    def test_adoption_requires_registered_uuid_and_credential(self):
        with self.assertRaises(ValueError):
            self.adopt(str(uuid4()))
        self.write("/etc/cube-telemetry", "b" * 64)
        with self.assertRaisesRegex(SystemExit, "凭据不一致"):
            self.adopt()
        self.assertFalse(any(self.path(p).exists() for p in self.markers))

    def test_adoption_is_idempotent_and_preserves_conflicts(self):
        for _ in range(2):
            with self.assertRaises(SystemExit) as result:
                self.adopt()
            self.assertEqual(result.exception.code, 0)
            for p in self.markers:
                self.assertEqual(self.path(p).read_text().strip(), self.uid)
                self.assertEqual(self.path(p).stat().st_mode & 0o777, 0o600)
        original = self.uid
        self.uid = str(uuid4())
        with self.assertRaisesRegex(ValueError, "UUID 不一致"):
            self.adopt()
        self.assertTrue(all(self.path(p).read_text().strip() == original for p in self.markers))

    def test_foreign_or_legacy_snapshot_never_used_on_login(self):
        for p in self.markers:
            self.write(p, self.uid)
        proof = SimpleNamespace(fingerprint=lambda bundle: "proof")
        with patch("pathlib.Path", self.path), patch.object(sys, "path", sys.path.copy()), \
                patch.dict(sys.modules, nodeproof=proof):
            read = runpy.run_path(REPLICA)["read"]
            path = "/var/lib/cube-replica/active/policy"
            def snapshot(**fields):
                self.write(path, json.dumps(dict(bundle=fields,proof="proof")))
                return read()
            self.assertTrue(snapshot(node=self.node, instance=self.uid))
            for args in (dict(node=self.node, instance=str(uuid4())),
                         dict(node="c1", instance=self.uid), dict(node=self.node)):
                with self.assertRaises(ValueError):
                    snapshot(**args)
            self.write(self.markers[1], str(uuid4()))
            with self.assertRaises(ValueError):
                snapshot(node=self.node, instance=self.uid)

    def test_local_collision_is_per_login_not_per_generation(self):
        self.write("/etc/passwd", "aa:x:1001:1001::/home/aa:/bin/bash")
        self.write("/etc/group", "aa:x:1001:\nzz:x:1010:")
        proof = SimpleNamespace(fingerprint=lambda b: "", verify_overrides=lambda *a: set())
        def user(uid):
            return dict(uid=uid, gid=uid, active=True,
                        groups=["cube-ssh-c3", "cube-full-c3", "cube-external-c3"])
        bundle = dict(instance=self.uid, groups={"cube-external-c3": 33010},
                      users={"aa": user(22001), "zz": user(22002)})
        with patch("pathlib.Path", self.path), patch.object(sys, "path", sys.path.copy()), \
                patch.dict(sys.modules, nodeproof=proof), \
                patch("subprocess.check_output", return_value="zz@cube::1010:1010::/disk/home/zz:/bin/zsh:\n"):
            render = runpy.run_path(REPLICA)["render"]
            result = render(bundle)
            self.assertEqual(result["passwd"], ["zz:*:1010:1010:zz:/disk/home/zz:/bin/zsh"])
            self.assertIn("sudo:*:27:zz", result["group"])
            self.assertNotIn("aa", "".join(result["group"]))
            bundle["users"]["zz"]["active"] = False
            self.assertIn("sudo:*:27:", render(bundle)["group"])
            del bundle["users"]["zz"]
            self.assertEqual(render(bundle)["passwd"], [])
            bundle["users"]["aa"]["groups"].clear()
            self.assertEqual(render(bundle)["passwd"], [])
