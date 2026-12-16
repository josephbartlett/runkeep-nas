"""Recover a generated WAV file and its timing cue without opening the originals."""

import hashlib
import json
import struct
import sys
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.access import EvidenceIndex
from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize

AUDIO = "take/pulse.wav"
CUE = "take/cue.json"


def measure(audio, cue):
    """Check a cue against the actual PCM samples. No playback is needed."""
    expected = json.loads(cue.read_bytes())["sample"]
    with wave.open(str(audio), "rb") as stream:
        if (stream.getnchannels(), stream.getsampwidth()) != (1, 2):
            raise ValueError("Expected 16-bit mono PCM")
        rate = stream.getframerate()
        data = stream.readframes(stream.getnframes())
    peak = max(enumerate(struct.iter_unpack("<h", data)), key=lambda item: abs(item[1][0]))[0]
    if peak != expected:
        raise ValueError("The recording and cue disagree")
    return {"peak_sample": peak, "time_ms": 1000 * peak / rate}


def demonstrate():
    with TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        source, vault, scratch = work / "source", work / "vault", work / "scratch"
        (source / "take").mkdir(parents=True)
        scratch.mkdir()
        samples = bytearray(8000 * 2)
        struct.pack_into("<h", samples, 2000 * 2, 16000)
        with wave.open(str(source / AUDIO), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "PCM"))
            stream.writeframes(samples)
        (source / CUE).write_bytes(b'{"sample":2000}')
        original = {p: hashlib.sha256((source / p).read_bytes()).hexdigest() for p in (AUDIO, CUE)}

        vault_id = initialize(vault, reserve=0)["vault_id"]
        writer = Client(vault, expect=vault_id)
        plan, receipt = work / "plan.json", work / "receipt.json"
        review = plan_run(
            writer,
            source,
            plan,
            project="audio",
            run="take-1",
            agent="recorder",
            keep=[AUDIO, CUE],
        )
        if {item["path"]: item["sha256"] for item in review["items"]} != original:
            raise RuntimeError("Unexpected input")
        saved = archive_run(writer, source, plan, receipt, review["plan_sha256"])

        # A real reader receives this digest independently from the trusted producer.
        index = EvidenceIndex([(receipt, saved["receipt_sha256"])])
        ref = index.one(project="audio", run="take-1", path=AUDIO)
        with ref.open(
            source=None,
            companions=[CUE],
            connect=lambda: Client(vault, expect=vault_id),
            scratch=scratch,
            max_bytes=32 * 1024,
        ) as view:
            if view.access != "recovered" or not view.root.is_relative_to(scratch):
                raise RuntimeError("Expected an archive-only read")
            result = measure(view.path, view.file(CUE))
            if result != {"peak_sample": 2000, "time_ms": 250}:
                raise RuntimeError("Unexpected measurement")
        if any(scratch.iterdir()):
            raise RuntimeError("Temporary files remain")
        if any(
            hashlib.sha256((source / p).read_bytes()).hexdigest() != h for p, h in original.items()
        ):
            raise RuntimeError("Originals changed")
        return {
            "access": "recovered",
            **result,
            "originals_intact": True,
            "temporary_files_left": 0,
        }


if __name__ == "__main__":
    print(json.dumps(demonstrate(), indent=2))
