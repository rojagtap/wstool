import hashlib
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch


class OptionalInstallerTests(unittest.TestCase):
    def test_optional_binary_is_checksum_verified_without_extracting_paths(self):
        path = Path(__file__).resolve().parents[1] / "install.py"
        spec = importlib.util.spec_from_file_location("release_installer", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:xz") as archive:
            for name, contents in [("bin/agentsync", b"synthetic binary fixture"), ("../../outside", b"never extracted")]:
                member = tarfile.TarInfo(name)
                member.size = len(contents)
                archive.addfile(member, io.BytesIO(contents))
        payload = data.getvalue()
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(module.platform, "machine", return_value="x86_64"), patch.object(module.platform, "system", return_value="Linux"), patch.dict(module.AGENTSYNC_DIGESTS, {"x86_64-unknown-linux-musl": digest}), patch.object(module.urllib.request, "urlopen", return_value=io.BytesIO(payload)):
                module.download_agentsync(root, False)
            self.assertEqual((root / "agentsync").read_bytes(), b"synthetic binary fixture")
            self.assertEqual([p.name for p in root.iterdir()], ["agentsync"])
            with patch.object(module.platform, "machine", return_value="x86_64"), patch.object(module.platform, "system", return_value="Linux"), patch.dict(module.AGENTSYNC_DIGESTS, {"x86_64-unknown-linux-musl": "0" * 64}), patch.object(module.urllib.request, "urlopen", return_value=io.BytesIO(payload)):
                with self.assertRaisesRegex(RuntimeError, "checksum"):
                    module.download_agentsync(root, True)
