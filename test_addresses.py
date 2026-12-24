"""Run rendered compute address changes against a temporary filesystem."""

import importlib.util
import subprocess
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parent


class Addresses(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        cfg = yaml.safe_load((ROOT / "config.example.yaml").read_text())
        cfg["site"].update(management_ip="192.0.2.10", host_suffix="-blue",
                           internal_domain="lab.example.net", transport="ip")
        cfg["join"]["management_ssh_port"] = 222
        (self.root / "config.yaml").write_text(yaml.safe_dump(cfg))
        self.pkg = self.root / "pkg"
        subprocess.run([sys.executable, str(ROOT / "configure.py"), "--config",
                        str(self.root / "config.yaml"), "--output", str(self.pkg)],
                       check=True, capture_output=True)
        spec = importlib.util.spec_from_file_location("addresses", self.pkg / "join/addresses.py")
        self.a = a = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(a)
        self.assertEqual(a.CONTROLLER, "management-blue.lab.example.net")
        self.write(a.CONFIG, (self.pkg / "join/cube-addresses.yaml").read_text())
        self.write(a.AGENT, (self.pkg / "agent/agent.py").read_text())
        self.write(a.API, (self.pkg / "ssh/connections.py").read_text())
        self.write(a.FORWARD, (self.pkg / "join/forward.service").read_text().replace("CUSER@", "usage12@"))
        for name in (a.PUSH, a.STREAM):
            self.write(name, "[192.0.2.10]:222 ssh-ed25519 fixture key comment\n")
        self.write("etc/hosts", "192.0.2.10 id-blue.lab.example.net printer # shared\n"
                   "192.0.2.10 management-blue.lab.example.net portal-blue.lab.example.net\n"
                   "192.0.2.101 backup\n# 192.0.2.10 comment\n")
        self.extra = 'restrict,from="192.0.2.10",command="/bin/other" ssh-ed25519 other\n'
        self.write(a.AUTH, self.extra + 'restrict,from="192.0.2.10",command="/usr/local/sbin/cube-links-node" ssh-ed25519 fixture\n')
        commands = patch.object(a, "run")
        self.run_service = commands.start()
        self.addCleanup(commands.stop)
        lookup = patch.object(a.socket, "getaddrinfo")
        self.lookup = lookup.start()
        self.addCleanup(lookup.stop)

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        path.chmod(0o600)

    def read(self, name):
        return (self.root / name).read_text()

    def change(self, ip="192.0.2.20", transport="dns"):
        target = self.a.CONTROLLER if transport == "dns" else ip
        self.lookup.return_value = [(2, 1, 6, "", (ip, 0))]
        self.write(self.a.CONFIG, f"management: {target}\n")
        self.a.apply(self.root)

    def test_install_already_current(self):
        self.a.apply(self.root)
        self.run_service.assert_not_called()
        self.lookup.assert_not_called()
        self.assertFalse((self.root / "var/backups").exists())
        join = self.pkg / "join"
        self.assertIn("python3-yaml", (join / "packages").read_text())
        self.assertNotIn("RemainAfterExit", (join / "cube-addresses.service").read_text())
        self.assertIn("OnUnitInactiveSec=60s", (join / "cube-addresses.timer").read_text())
        self.assertIn("systemctl enable --now cube-addresses.timer", (join / "install-addresses").read_text())
        install = (join / "install.py").read_text()
        self.assertIn("--exclude=etc/hosts", install)
        self.assertLess(install.index("join/packages"), install.index("join/services"))
        self.assertLess(install.index("join/services"), install.index("join/links"))
        subprocess.run(["bash", "-n", str(self.pkg / "join/install-addresses")], check=True)
        self.assertIn("bash cube-compute/join/install-addresses", (self.pkg / "join/links").read_text())

    def test_round_trip(self):
        a = self.a
        old = self.read(a.AUTH)
        hosts = self.read("etc/hosts")
        self.change()
        for name in (a.PUSH, a.STREAM):
            self.assertEqual(self.read(name), f"[{a.CONTROLLER}]:222 ssh-ed25519 fixture key comment\n")
        self.assertIn("usage12@" + a.CONTROLLER, self.read(a.FORWARD))
        self.assertIn("ssh -p 222 ", self.read(a.FORWARD))
        self.assertIn("@" + a.CONTROLLER, self.read(a.AGENT))
        self.assertIn('HTTPSConnection("' + a.CONTROLLER + '"', self.read(a.API))
        self.assertEqual(hosts, self.read("etc/hosts"))
        self.assertTrue(self.read(a.AUTH).startswith(self.extra + 'restrict,from="192.0.2.20"'))
        self.assertEqual((self.root / a.AUTH).stat().st_mode & 0o777, 0o600)
        backup, = (self.root / "var/backups/cube-addresses").iterdir()
        self.assertEqual((backup / a.AUTH).read_text(), old)
        self.run_service.assert_any_call("systemctl", "try-restart", "sssd", "cube-agent", "cube-forward")
        self.assertEqual(a.plan(self.root), {})
        self.change("192.0.2.20", "ip")
        self.assertIn("[192.0.2.20]:222", self.read(a.PUSH))
        self.assertIn("usage12@192.0.2.20", self.read(a.FORWARD))
        self.assertEqual(a.plan(self.root), {})

    def test_independent_usage_pin_survives_management_move(self):
        a = self.a
        usage = "usage.lab.example.net"
        self.write(a.USAGE_HOST, usage + "\n")
        unit = self.read(a.FORWARD).replace("usage12@192.0.2.10", "usage12@" + usage)
        self.write(a.FORWARD, unit)
        pin = f"[{usage}]:222 ssh-ed25519 usage-pin\n"
        self.write(a.STREAM, pin)
        self.change()
        self.change("192.0.2.30", "ip")
        self.assertIn("192.0.2.30", self.read(a.PUSH))
        self.assertEqual(self.read(a.FORWARD), unit)
        self.assertEqual(self.read(a.STREAM), pin)
        self.assertFalse(any("cube-forward" in c.args for c in self.run_service.call_args_list))

    def test_independent_usage_must_match_its_pin_and_forward(self):
        a = self.a
        usage = "usage.lab.example.net"
        self.write(a.USAGE_HOST, usage + "\n")
        with self.assertRaises(ValueError):
            self.change()
        self.write(a.FORWARD, self.read(a.FORWARD).replace("usage12@192.0.2.10", "usage12@" + usage))
        with self.assertRaises(ValueError):
            self.change()
        self.assertIn("192.0.2.10", self.read(a.PUSH))
        self.run_service.assert_not_called()

    def test_no_collector_dns_ip_change(self):
        a = self.a
        for name in (a.FORWARD, a.STREAM):
            (self.root / name).unlink()
        self.change()
        self.run_service.reset_mock()
        self.lookup.return_value = [(2, 1, 6, "", ("192.0.2.30", 0))]
        a.apply(self.root)
        self.run_service.assert_any_call("systemctl", "try-restart", "sssd", "cube-agent")
        self.assertIn('from="192.0.2.30"', self.read(a.AUTH))
        self.run_service.reset_mock()
        a.apply(self.root)
        self.run_service.assert_not_called()
        self.lookup.assert_called_with(a.CONTROLLER, None, socket.AF_INET, socket.SOCK_STREAM)

    def test_reject_before_writes(self):
        a = self.a
        for text in ("management: 127.0.0.1", "management: other.example.net",
                     "management: 192.0.2.1\nmanagement: 192.0.2.2",
                     "management: 192.0.2.1\ntransport: ip"):
            with self.assertRaises(ValueError):
                a.read_settings(text)
        self.lookup.assert_not_called()
        self.write(a.PUSH, "[other.example.net]:222 ssh-ed25519 unrelated\n")
        with self.assertRaises(ValueError):
            self.change()
        self.assertIn("192.0.2.10", self.read(a.AGENT))
        self.run_service.assert_not_called()

    def test_dns_preflight(self):
        a = self.a
        self.write(a.CONFIG, f"management: {a.CONTROLLER}\n")
        first = (2, 1, 6, "", ("192.0.2.10", 0))
        second = (2, 1, 6, "", ("192.0.2.20", 0))
        for records in ([], [first, second], [(2, 1, 6, "", ("127.0.0.1", 0))]):
            self.lookup.return_value = records
            with self.assertRaises(ValueError):
                a.apply(self.root)
        self.run_service.assert_not_called()
        self.assertFalse((self.root / "var/backups").exists())
        self.lookup.return_value = [first, first]
        (self.root / "etc/hosts").unlink()
        a.apply(self.root)
        self.assertFalse((self.root / "etc/hosts").exists())
        self.assertIn(a.CONTROLLER, self.read(a.AGENT))

    def test_rollback(self):
        a = self.a
        original = {n: self.read(n) for n in (a.AGENT, a.API, a.PUSH, a.STREAM, a.FORWARD, a.AUTH, "etc/hosts")}
        self.run_service.side_effect = [None, RuntimeError("restart"), None, None]
        with self.assertRaisesRegex(RuntimeError, "restart"):
            self.change()
        self.assertEqual(original, {n: self.read(n) for n in original})
        self.assertEqual(self.run_service.call_count, 4)
