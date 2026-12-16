import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from runkeep_nas.client import Client
from runkeep_nas.probe import verify_transfer
from runkeep_nas.store import initialize


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "vault"
        self.identity = initialize(self.root, reserve=0)["vault_id"]
        self.client = Client(self.root, expect=self.identity)

    def test_repeatable_transfer_holds_sources_and_never_duplicates_bytes(self):
        first = verify_transfer(self.client)
        second = verify_transfer(self.client)
        self.assertEqual((first["records_added"], first["objects_added"]), (3, 2))
        self.assertEqual((second["records_added"], second["objects_added"]), (0, 0))
        self.assertEqual(first["report_id"], second["report_id"])
        self.assertEqual(
            first["payload_sha256"], hashlib.sha256(bytes(range(256)) * 1024).hexdigest()
        )
        self.assertEqual(self.client.request("audit")["verified_objects"], 2)
        future = self.client.request("plan", in_days=365)
        self.assertEqual(set(future["held"]), {first["report_id"], *first["source_ids"]})

    def test_cli_requires_explicit_write_and_refuses_config_for_local_targets(self):
        command = [sys.executable, "-B", "-m", "runkeep_nas", "--vault", str(self.root)]
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNKEEP_")}
        for tail in (["verify-transfer"], ["--ssh-config", "unknown", "stats"]):
            result = subprocess.run(command + tail, env=env, capture_output=True, check=False)
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.client.request("stats")["records"], 0)
        out = subprocess.check_output(command + ["verify-transfer", "--write-sample"], env=env)
        self.assertEqual(json.loads(out)["verified_restores"], 3)

    def test_ssh_config_is_one_argument_and_cannot_replace_the_destination(self):
        cfg = self.base / "client configuration"
        cfg.write_text("Host demo\n", encoding="utf-8")
        client = Client(ssh="demo", expect=self.identity, ssh_config=cfg)
        self.assertEqual(client.command[1:3], ["-F", str(cfg)])
        self.assertEqual(client.command[-2:], ["demo", "runkeep-gateway"])
        for setting in ("StrictHostKeyChecking=yes", "ClearAllForwardings=yes", "ForwardAgent=no"):
            self.assertIn("-o" + setting, client.command)
        for target in (self.base, self.base / "missing"):
            with self.assertRaises(ValueError):
                Client(ssh="demo", expect=self.identity, ssh_config=target)
        with self.assertRaises(ValueError):
            Client(self.root, ssh_config=cfg)
        with self.assertRaises(ValueError):
            Client(ssh="-F", expect=self.identity, ssh_config=cfg)
