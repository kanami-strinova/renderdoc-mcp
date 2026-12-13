import base64
import json
import math
import os
import struct
import subprocess
import sys
import unittest
from io import BytesIO
from types import SimpleNamespace as NS

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

from renderdoc_mcp.replay import Replay, decode_vertex, walk_actions
from renderdoc_mcp.server import page, rank_actions, shader_excerpt
from renderdoc_mcp.worker import Worker


class Helpers(unittest.TestCase):
    def test_nested_marker(self):
        leaf = NS(children=[])
        root = NS(customName="post", children=[NS(customName="fog", children=[leaf])])
        self.assertEqual(list(walk_actions([root])), [(leaf, ("post", "fog"))])

    def test_missing_timing(self):
        rows = [
            {"event_id": i, "gpu_ms": t, "kind": "draw"}
            for i, t in [(1, None), (2, 0), (3, 4.3), (4, 4.3)]
        ]
        rows.append({"event_id": 5, "gpu_ms": 50, "kind": "dispatch"})
        result = rank_actions(rows, "gpu", "draw", 0, 8)
        self.assertEqual([r["event_id"] for r in result["items"]], [3, 4, 2, 1])
        self.assertEqual(result["measured"], 3)
        self.assertIn("warning", result)
        self.assertEqual(page(rows, 0, 2)["next_offset"], 2)
        self.assertEqual(page(rows, 20, 1)["items"], [])

    def test_unavailable_counter(self):
        replay = Replay.__new__(Replay)
        replay.timings = None
        replay.c = NS(EnumerateCounters=list)
        replay.rd = NS(GPUCounter=NS(EventGPUDuration=99))
        replay.actions = {}
        self.assertEqual(replay.actions_list(timed=True), [])
        self.assertEqual(replay.timings, {})

    def test_nonfinite_vertices_are_json(self):
        position = decode_vertex(struct.pack("=4f", math.inf, math.nan, 0, 0))
        json.dumps(position, allow_nan=False)
        self.assertNotIn("ndc", position)

    def test_indexed_mesh_restart_and_base(self):
        replay = Replay.__new__(Replay)
        mesh = NS(
            vertexResourceId=1,
            indexResourceId=2,
            vertexByteStride=16,
            indexByteStride=2,
            indexByteOffset=2,
            vertexByteOffset=16,
            vertexByteSize=32,
            allowRestart=True,
            restartIndex=65535,
            numIndices=3,
            baseVertex=-1,
            topology="TriangleStrip",
        )
        pos = NS(systemValue="position", compCount=4, varType="float")
        replay.rd = NS(
            ShaderStage=NS(Vertex=1),
            MeshDataStage=NS(VSOut=1),
            ShaderBuiltin=NS(Position="position"),
            VarType=NS(Float="float"),
            ResourceId=lambda: 0,
        )
        replay.actions = {7: (NS(numInstances=1), "draw", ())}
        buffers = {
            1: bytes(16) + struct.pack("=8f", 1, 1, 2, 2, 6, 0, 0, 2),
            2: struct.pack("=4H", 0, 2, 65535, 1),
        }
        replay.c = NS(
            GetPostVSData=lambda *args: mesh, GetBufferData=lambda b, i, n: buffers[b][i : i + n]
        )
        replay._select = lambda _: NS(GetShaderReflection=lambda _: NS(outputSignature=[pos]))
        rows = replay.mesh(7, 0, 3)["positions"]
        self.assertEqual([r.get("index") for r in rows], [1, None, 0])
        self.assertEqual(rows[0]["ndc"], [3, 0, 0])
        self.assertTrue(rows[1]["restart"])

    def test_numbered_shader(self):
        result = shader_excerpt({"text": "a\nb\nc"}, 2, 1)
        self.assertEqual((result["code"], result["next_line"]), ("2: b", 3))
        self.assertLess(len(shader_excerpt({"text": "x" * 100000}, 1, 1)["code"]), 2050)

    def test_capture_validation(self):
        with self.assertRaisesRegex(ValueError, "rdc"):
            Worker(__file__)

    def test_check_command(self):
        result = subprocess.run(
            [sys.executable, "-m", "renderdoc_mcp", "--demo", "--check"],
            capture_output=True,
            check=True,
            timeout=30,
        )
        self.assertEqual(json.loads(result.stdout)["draws"], 2)


class Protocol(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, args, demo):
        params = StdioServerParameters(command=sys.executable, args=["-m", "renderdoc_mcp", *args])
        async with stdio_client(params) as (rx, tx), ClientSession(rx, tx) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            self.assertEqual(len(tools), 8)
            self.assertTrue(all(t.annotations.readOnlyHint for t in tools))

            async def call(name, **kwargs):
                result = await client.call_tool(name, kwargs)
                self.assertFalse(result.isError, str(result.content)[:500])
                return json.loads(result.content[0].text)

            summary = await call("capture_summary")
            self.assertEqual((summary["demo"], summary["api"], summary["draws"]), (demo, "D3D11", 2))
            draws = await call("list_drawcalls", order="gpu", kind="draw")
            self.assertEqual(draws["total"], 2)
            first, last = sorted(r["event_id"] for r in draws["items"])
            pipeline = await call("inspect_pipeline", event_id=last)
            target = pipeline["color_targets"]["0"]
            textures = await call("list_textures", search=target)
            self.assertEqual(textures["items"][0]["width"], 256)
            shader = await call("inspect_shader", stage="vertex", event_id=last)
            self.assertEqual(shader["kind"], "source")
            self.assertIn("8:     pos.x += 2.0", shader["code"])
            before = await call("mesh_positions", event_id=first, count=3)
            after = await call("mesh_positions", event_id=last, count=3)
            self.assertEqual([r["ndc"][0] for r in before["positions"]], [-0.75, 0, 0.75])
            self.assertEqual([r["ndc"][0] for r in after["positions"]], [1.25, 2, 2.75])
            await call("debug_messages")
            pixels = []
            for event in (first, last):
                preview = await client.call_tool(
                    "preview_texture", {"event_id": event, "resource_id": target}
                )
                self.assertFalse(preview.isError, str(preview.content)[:150])
                image = preview.content[0]
                self.assertEqual(image.mimeType, "image/png")
                with Image.open(BytesIO(base64.b64decode(image.data))) as png:
                    self.assertEqual(len(png.getcolors()), 2)
                    pixels.append(png.tobytes())
            self.assertEqual(*pixels)
            for name, invalid in [
                ("inspect_pipeline", {"event_id": last + 1234}),
                ("mesh_positions", {"event_id": first, "count": 0}),
                ("preview_texture", {"event_id": first, "resource_id": "../arbitrary"}),
                ("inspect_shader", {"event_id": first, "stage": "bogus"}),
            ]:
                self.assertTrue((await client.call_tool(name, invalid)).isError, name)
            self.assertEqual((await call("capture_summary"))["draws"], 2)

    async def test_demo_stdio(self):
        await self.exercise(["--demo"], True)

    @unittest.skipUnless(os.getenv("TRIANGLE_CAPTURE"), "set TRIANGLE_CAPTURE for real D3D11 replay")
    async def test_real_stdio(self):
        args = ["--capture", os.environ["TRIANGLE_CAPTURE"]]
        if os.getenv("QRENDERDOC"):
            args += ["--qrenderdoc", os.environ["QRENDERDOC"]]
        await self.exercise(args, False)


if __name__ == "__main__":
    unittest.main()
