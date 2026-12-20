"""Optional components are tested without downloads or a running service."""

import base64
import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from examples.depot import DAY, PROFILE, observe
from examples.service import PROFILE as SERVICE
from examples.service import TESTS, record
from examples.shift import PROFILE as SHIFT
from examples.shift import archive
from runkeep_nas.client import Client
from runkeep_nas.store import initialize


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Install the previews extra")
class ReplayTests(unittest.TestCase):
    def test_pixel_digest_matches_independent_rgba_conversions(self):
        from PIL import Image

        from runkeep_nas.replay import png_pixels

        for mode in ("1", "L", "P", "LA", "RGB", "RGBA", "I;16", "RGB-key"):
            with self.subTest(mode=mode):
                with Image.new(mode.split("-")[0], (17, 13)) as im:
                    if mode == "P":
                        im.putpalette([n % 256 for n in range(768)])
                        im.info["transparency"] = 0
                    if mode == "RGB-key":
                        im.info["transparency"] = (0, 0, 0)
                    bands = len(im.getbands())
                    im.putpixel((0, 0), tuple(range(1, bands + 1)) if bands > 1 else 1)
                    raw = io.BytesIO()
                    im.save(raw, format="PNG")
                with Image.open(io.BytesIO(raw.getvalue())) as check:
                    digest = hashlib.sha256(check.convert("RGBA").tobytes()).hexdigest()
                self.assertEqual(png_pixels(raw.getvalue()), (17, 13, digest))

    def test_pixel_digest_refuses_invalid_input_and_oversized_dimensions(self):
        from PIL import Image

        from runkeep_nas.replay import png_pixels

        with Image.new("RGB", (1, 1)) as im:
            raw = io.BytesIO()
            im.save(raw, format="PNG")
            wrong = io.BytesIO()
            im.save(wrong, format="JPEG")
        with Image.new("L", (10001, 1)) as wide:
            oversized = io.BytesIO()
            wide.save(oversized, format="PNG")
        for bad in (
            raw.getvalue()[:32],
            bytearray(raw.getvalue()),
            wrong.getvalue(),
            oversized.getvalue(),
            b"",
            "local.png",
        ):
            with self.assertRaises(ValueError):
                png_pixels(bad)

    def test_same_pixels_cannot_substitute_for_a_verified_file(self):
        from PIL import Image, PngImagePlugin

        from runkeep_nas.replay import png_pixels

        a, b = io.BytesIO(), io.BytesIO()
        comment = PngImagePlugin.PngInfo()
        comment.add_text("description", "second copy")
        with Image.new("RGB", (3, 2), (5, 10, 15)) as im:
            im.save(a, format="PNG")
            im.save(b, format="PNG", pnginfo=comment)
        self.assertNotEqual(a.getvalue(), b.getvalue())
        self.assertEqual(png_pixels(a.getvalue()), png_pixels(b.getvalue()))

    def test_reject_animation_and_permissive_decoder(self):
        from unittest.mock import patch

        from PIL import Image, ImageFile

        from runkeep_nas.replay import png_pixels

        still, sequence = io.BytesIO(), io.BytesIO()
        with Image.new("RGB", (5, 3), "red") as first, Image.new("RGB", (5, 3), "blue") as last:
            first.save(still, format="PNG")
            first.save(sequence, format="PNG", save_all=True, append_images=[last])
        with self.assertRaisesRegex(ValueError, "one bounded PNG"):
            png_pixels(sequence.getvalue())
        with patch.object(ImageFile, "LOAD_TRUNCATED_IMAGES", True):
            with self.assertRaisesRegex(ValueError, "Strict"):
                png_pixels(still.getvalue())
        self.assertEqual(png_pixels(still.getvalue())[:2], (5, 3))


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.vault = self.base / "vault"
        initialize(self.vault, reserve=0)

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Install the previews extra")
    def test_previews_are_opt_in_bounded_and_strip_exif(self):
        from PIL import Image

        from runkeep_nas.report import report

        c = Client(self.vault)
        picture = self.base / "result.jpg"
        marker = "private camera description"
        exif = Image.Exif()
        exif[270] = marker
        with Image.new("RGB", (960, 640), (24, 31, 42)) as im:
            im.save(picture, exif=exif)
        self.assertIn(marker.encode(), picture.read_bytes())
        kw = dict(project="example", run="demo", agent="camera")
        row = c.put(picture, **kw)["record"]
        picture.write_bytes(b"malformed image")
        c.put(picture, **kw)
        out = self.base / "report.html"
        self.assertEqual(report(c, self.base / "normal.html")["previews"], 0)
        self.assertEqual(report(c, out, previews=True)["previews"], 1)
        data = json.loads(
            out.read_text("utf-8").split('id="payload">', 1)[1].split("</script>", 1)[0]
        )
        raw = base64.b64decode(data["images"][row["sha256"]], validate=True)
        self.assertNotIn(marker.encode(), raw)
        with Image.open(io.BytesIO(raw)) as decoded:
            self.assertEqual(decoded.size, (600, 400))
            self.assertFalse(decoded.getexif())

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the mcp extra")
    async def test_mcp_stdio(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        src, dst = self.base / "in", self.base / "out"
        src.mkdir()
        dst.mkdir()
        (src / "sample.txt").write_bytes(b"abcdef")
        (src / "finding.md").write_bytes(b"Six bytes were received.\n")
        for enabled in (False, True):
            args = ["-B", "-m", "runkeep_nas", "--vault", str(self.vault), "mcp"]
            if enabled:
                args += ["--inbox", str(src), "--outbox", str(dst), "--trace"]
            params = StdioServerParameters(command=sys.executable, args=args)
            async with stdio_client(params) as streams, ClientSession(*streams) as session:
                await session.initialize()
                names = {t.name for t in (await session.list_tools()).tools}
                self.assertEqual(len(names), 7 if enabled else 4)
                self.assertIn("find_evidence", names)
                if not enabled:
                    self.assertNotIn("trace_evidence", names)
                    self.assertNotIn("archive_evidence", names)
                    self.assertNotIn("restore_evidence", names)
                    continue
                kw = {"project": "demo", "run": "nightly", "agent": "runner"}
                denied = await session.call_tool("archive_evidence", dict(kw, filename="../secret"))
                self.assertTrue(denied.isError)
                added = await session.call_tool("archive_evidence", dict(kw, filename="sample.txt"))
                self.assertFalse(added.isError)
                key = added.structuredContent["record"]["id"]
                traced = await session.call_tool("trace_evidence", {"evidence_id": key})
                self.assertEqual(traced.structuredContent["status"], "complete")
                self.assertEqual(traced.structuredContent["sources"], [key])
                self.assertFalse(traced.structuredContent["payloads_verified"])
                linked = await session.call_tool(
                    "archive_evidence", dict(kw, filename="finding.md", parents=[key])
                )
                self.assertFalse(linked.isError)
                finding = linked.structuredContent["record"]["id"]
                request = {"evidence_id": finding}
                partial = await session.call_tool("trace_evidence", dict(request, limit=1))
                self.assertEqual(partial.structuredContent["status"], "incomplete")
                self.assertEqual(
                    partial.structuredContent["issues"], [{"id": key, "reason": "limit"}]
                )
                followed = await session.call_tool("trace_evidence", request)
                self.assertEqual(followed.structuredContent["status"], "complete")
                self.assertEqual(followed.structuredContent["sources"], [key])
                self.assertEqual(list(dst.iterdir()), [])
                denied = await session.call_tool(
                    "trace_evidence", {"evidence_id": key, "limit": 65}
                )
                self.assertTrue(denied.isError)
                found = await session.call_tool("find_evidence", {"query": "sample"})
                self.assertEqual(found.structuredContent["records"][0]["id"], key)
                restored = await session.call_tool("restore_evidence", {"evidence_id": key})
                self.assertFalse(restored.isError)
                self.assertEqual((dst / (key + ".bin")).read_bytes(), b"abcdef")

    @unittest.skipUnless(
        os.environ.get("RUNKEEP_TEST_MODEL"),
        "Set RUNKEEP_TEST_MODEL to the verified local model directory",
    )
    def test_semantic_ranking(self):
        c = Client(self.vault, model=os.environ["RUNKEEP_TEST_MODEL"])
        src = self.base / "job.txt"
        src.write_bytes(b"data")
        for name, note in [
            ("a", "Nearly full disk. No free bytes remain on the hard drive."),
            ("b", "A tropical bird eating berries in a tree."),
        ]:
            c.put(src, project="demo", run=name, agent="test", note=note)
        self.assertEqual(c.request("index")["new_vectors"], 2)
        self.assertEqual(c.request("index")["new_vectors"], 0)
        result = c.request("find", query="out of storage space", semantic=True)
        self.assertEqual(result["unindexed"], 0)
        self.assertEqual(result["records"][0]["run"], "a")

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the mcp extra")
    async def test_questions_are_opt_in_and_have_no_transfer_arguments(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        client = Client(self.vault)
        record = observe(client, self.base)
        observe(client, self.base, closed=True)
        args = [
            "-B",
            "-m",
            "runkeep_nas",
            "--vault",
            str(self.vault),
            "mcp",
            "--questions",
            str(PROFILE),
        ]
        params = StdioServerParameters(command=sys.executable, args=args)
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            self.assertEqual(
                set(tools),
                {
                    "find_evidence",
                    "inspect_evidence",
                    "archive_status",
                    "preview_retention",
                    "ask_evidence",
                },
            )
            self.assertEqual(
                set(tools["ask_evidence"].inputSchema["properties"]), {"question", "date"}
            )
            request = {"question": "When did the last truck enter?"}
            undated = await session.call_tool("ask_evidence", request)
            self.assertEqual(undated.structuredContent, {"status": "needs_date"})
            dated = await session.call_tool("ask_evidence", dict(request, date=DAY))
            self.assertFalse(dated.isError)
            answer = dated.structuredContent
            self.assertEqual(answer["observation_id"], record["id"])
            self.assertEqual(len(answer["sources"]), 2)
            self.assertNotIn("path", answer)
            self.assertNotIn("note", answer)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the mcp extra")
    async def test_timeline_and_event_questions_can_share_one_stdio_server(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        client = Client(self.vault)
        note = observe(client, self.base)
        review = archive(client, self.base)
        args = [
            "-B",
            "-m",
            "runkeep_nas",
            "--vault",
            str(self.vault),
            "mcp",
            "--questions",
            str(PROFILE),
            "--timeline",
            str(SHIFT),
        ]
        params = StdioServerParameters(command=sys.executable, args=args)
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            self.assertEqual(len(tools), 6)
            self.assertNotIn("archive_evidence", tools)
            self.assertNotIn("restore_evidence", tools)
            self.assertEqual(
                set(tools["ask_timeline"].inputSchema["properties"]), {"question", "date"}
            )
            request = dict(question="How long was the depot full?", date=DAY)
            answer = (await session.call_tool("ask_timeline", request)).structuredContent
            self.assertEqual(answer["review_id"], review["id"])
            self.assertEqual(answer["total_seconds"], 200)
            self.assertNotIn("events", answer)
            request["question"] = "When did the last van arrive?"
            prior = (await session.call_tool("ask_evidence", request)).structuredContent
            self.assertEqual(prior["observation_id"], note["id"])

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the mcp extra")
    async def test_comparison_has_a_fixed_profile_without_transfer_tools(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        from runkeep_nas.comparison import compare_runs
        from runkeep_nas.time_queries import load_profile

        client = Client(self.vault)
        for key in TESTS:
            record(client, self.base, key)
        args = [
            "-B",
            "-m",
            "runkeep_nas",
            "--vault",
            str(self.vault),
            "mcp",
            "--compare",
            str(SERVICE),
        ]
        params = StdioServerParameters(command=sys.executable, args=args)
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            self.assertEqual(
                set(tools),
                {
                    "find_evidence",
                    "inspect_evidence",
                    "archive_status",
                    "preview_retention",
                    "compare_runs",
                },
            )
            self.assertEqual(
                set(tools["compare_runs"].inputSchema["properties"]), {"subject", "runs", "basis"}
            )
            query = dict(subject="ready", runs=list(TESTS), basis="elapsed")
            result = await session.call_tool("compare_runs", query)
            self.assertFalse(result.isError)
            self.assertEqual(
                result.structuredContent, compare_runs(client, load_profile(SERVICE), **query)
            )
            invalid = await session.call_tool("compare_runs", dict(query, runs=list(TESTS)[:1]))
            self.assertEqual(invalid.structuredContent, {"status": "invalid_runs"})
