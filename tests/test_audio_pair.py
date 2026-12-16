"""The example must use recovered samples, even while its originals exist."""

import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from examples import audio_pair


class AudioPairTests(unittest.TestCase):
    def test_archive_only_with_originals_present(self):
        with patch("runkeep_nas.access._local", side_effect=AssertionError("local fallback")):
            self.assertEqual(
                audio_pair.demonstrate(),
                {
                    "access": "recovered",
                    "peak_sample": 2000,
                    "time_ms": 250,
                    "originals_intact": True,
                    "temporary_files_left": 0,
                },
            )

    def test_reader_refuses_a_mismatched_cue(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio, cue = Path(tmp) / "pulse.wav", Path(tmp) / "cue.json"
            with wave.open(str(audio), "wb") as stream:
                stream.setparams((1, 2, 8000, 0, "NONE", "PCM"))
                stream.writeframes(b"\0\0\xff\x7f")
            cue.write_bytes(b'{"sample":0}')
            with self.assertRaisesRegex(ValueError, "recording and cue disagree"):
                audio_pair.measure(audio, cue)
