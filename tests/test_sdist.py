"""The source archive must include the examples used by the operator guide."""

import hashlib
import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from tools.check_sdist import check_archive


class SourceDistributionTests(unittest.TestCase):
    def test_operator_example_is_required_byte_for_byte(self):
        prefix = "runkeep_nas-0.1.0"
        script = "examples/Invoke-SupervisedRead.ps1"
        expected = {script: hashlib.sha256(b"example").digest()}
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "source.tar.gz"
            for entries, error in [
                ([], "Missing"),
                ([(script, b"modified")], "Changed"),
                ([(script, b"example"), (script.upper(), b"example")], "duplicate"),
                ([("../outside", b"x")], "Unsafe"),
                ([(script, b"example")], None),
            ]:
                with self.subTest(entries=entries):
                    with tarfile.open(archive, "w:gz") as output:
                        for name, data in entries:
                            member = tarfile.TarInfo(prefix + "/" + name)
                            member.size = len(data)
                            output.addfile(member, io.BytesIO(data))
                    if error:
                        with self.assertRaisesRegex(ValueError, error):
                            check_archive(archive, prefix, expected)
                    else:
                        check_archive(archive, prefix, expected)
