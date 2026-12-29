import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent


class ConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / "release"
        self.config = self.root / "config.yaml"
        self.data = yaml.safe_load((ROOT / "config.example.yaml").read_text())
        self.data["site"].update(
            internal_domain="campus.example.net",
            external_domain="outside.example.net",
            host_suffix="",
            management_ip="198.51.100.9",
        )

    def render(self, success=True, extra=""):
        self.config.write_text(yaml.safe_dump(self.data) + extra)
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "configure.py"),
                "--config",
                str(self.config),
                "--output",
                str(self.target),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)

    def test_explicit_ip_transport(self):
        self.data["site"]["transport"] = "ip"
        self.data["join"]["management_ssh_port"] = 222
        self.render()
        for file in ("agent/agent.py","ssh/connections.py","join/forward.service","join/configure"):
            content=(self.target/file).read_text()
            self.assertIn("198.51.100.9",content)
            self.assertNotIn("management.campus.example.net",content)
        self.assertIn("[198.51.100.9]:222",(self.target/"join/configure").read_text())

    def test_service_name(self):
        self.data["ldap"]["reader"] = "CUBE_DIRECTORY_2"
        self.render()
        for f in ['ssh/sssd.conf']:
            self.assertIn("CUBE_DIRECTORY_2", (self.target / f).read_text())

    def test_reject_invalid_service_names(self):
        for name in ("CUBE_Lower", "CUBE@LDAP", "CUBE_", "CUBE_WEB_LOGOUT", "CUBE__X"):
            with self.subTest(name=name):
                self.data["ldap"]["reader"] = name
                self.render(False)

    def test_only_remote_node_agent(self):
        self.render()
        self.assertFalse((self.target / "agent/cube-local-proof.service").exists())
        self.assertNotIn("--local", (self.target / "agent/agent.py").read_text())
        full = (self.target / "sudo/install-full").read_text()
        self.assertNotIn("cube-sudo-m", full)
        self.assertIn("cube-full-", full)

    def test_invalid(self):
        self.render(False, "site: {}\n")
        self.render(False, "typo: true\n")
        self.data["site"]["host_suffix"] = "; bad"
        self.render(False)
        self.assertFalse(self.target.exists())

    def test_output(self):
        self.render()
        self.assertEqual(self.target.stat().st_mode & 0o077, 0)
        self.assertFalse((self.target / "config.yaml").exists())
        self.render(False)
        for p in self.target.rglob("*"):
            if p.is_file() and "vendor" not in p.parts:
                text = p.read_text()
                for old in (
                    "192.0.2.229",
                    "internal.example.org",
                    "external.example.org",
                ):
                    self.assertNotIn(old, text, str(p))
                if p.suffix == ".py":
                    compile(text, str(p), "exec")
                if p.suffix in (".yml", ".yaml"):
                    yaml.safe_load(text)

    def test_onboarding(self):
        self.render()
        join = self.target / "join"
        for script in ("links", "configure", "external"):
            subprocess.run(["bash", "-n", str(join / script)], check=True)
        self.assertIn('restrict,from="198.51.100.9"', (join / "links").read_text())
        self.assertIn('keys["host"]', (join / "install.py").read_text())
        setup = (join / "configure").read_text()
        self.assertLess(
            setup.index("systemctl disable --now"),
            setup.index("systemctl enable --now sssd"),
        )
        self.assertNotIn("-ge 3", (join / "external").read_text())

    def test_local_access(self):
        self.data["ssh"]["recovery_user"] = "host.admin"
        self.render()

        def text(name):
            return (self.target / name).read_text()

        preflight = text("join/install.py").split('sys.exit("已有登录')[0]
        self.assertIn("/etc/sudoers.d/cube-full", preflight)
        self.assertIn("/etc/sudoers.d/cube-compute-admins", preflight)
        self.assertIn('recovery = "host.admin"', text("join/install.py"))
        self.assertIn("recovery=host.admin", text("ssh/activate"))
        self.assertTrue(text("ssh/ssh.conf").startswith("Match Group cube-compute\n"))
        self.assertIn("AuthorizedKeysFile none", text("ssh/ssh.conf"))
        self.assertIn("bash cube-compute/sudo/install-full", text("join/configure"))
        self.assertNotIn("%sudo", text("sudo/full.sudoers"))
        self.assertIn("%@FULL_GROUP@", text("sudo/full.sudoers"))

    def test_controller_transports(self):
        self.data["site"]["host_suffix"] = "-private"
        self.render()
        host = "management-private.campus.example.net"
        self.assertEqual(yaml.safe_load((self.target / "join/cube-addresses.yaml").read_text()),
                         {"management": host})
        for path, marker in (
            ("agent/agent.py", "@" + host),
            ("join/forward.service", "@" + host),
            ("join/configure", "write_text('" + host + " '"),
            ("ssh/connections.py", 'HTTPSConnection("' + host + '"'),
        ):
            text = (self.target / path).read_text()
            self.assertIn(marker, text, path)
            self.assertNotIn("198.51.100.9", text, path)
        keys = (self.target / "join/configure").read_text()
        self.assertEqual(keys.count("write_text('" + host + " '"), 2)
        self.assertIn('restrict,from="198.51.100.9"', (self.target / "join/links").read_text())

    def test_component(self):
        self.data["ssh"]["tunnel_port"] = 3222
        self.data["join"]["management_ssh_port"] = 222
        self.data["ldap"]["port"] = 1636
        self.render()
        ssh = self.target / "ssh"
        self.assertIn("Port 3222", (ssh / "sshd.conf").read_text())
        self.assertIn("ListenAddress 127.0.0.1", (ssh / "sshd.conf").read_text())
        self.assertIn("lookup_family_order = ipv4_only", (ssh / "sssd.conf").read_text())
        self.assertIn('source_address=("0.0.0.0", 0)', (ssh / "connections.py").read_text())
        self.assertIn('"-4",', (self.target / "agent/agent.py").read_text())
        self.assertIn("0100007F:%04X" % 3222, (ssh / "connections.py").read_text())
        self.assertIn(
            "ldaps://id.campus.example.net:1636", (ssh / "sssd.conf").read_text()
        )
        self.assertIn(
            "[management.campus.example.net]:222", (self.target / "join/configure").read_text()
        )
        self.assertIn("ssh -p 222 ", (self.target / "join/forward.service").read_text())
