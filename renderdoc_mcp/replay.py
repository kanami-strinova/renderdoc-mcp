"""Replay operations for qrenderdoc's embedded Python 3.8. No pip dependencies."""

import base64
import math
import os
import struct
from pathlib import Path


def require_ok(status):
    if not status.OK():
        raise RuntimeError(status.Message())


def walk_actions(roots):
    """Yield individual GPU events with their enclosing marker path."""
    todo = [(a, ()) for a in reversed(roots)]
    while todo:
        action, markers = todo.pop()
        if action.children:
            group = markers + ((action.customName,) if action.customName else ())
            todo.extend((a, group) for a in reversed(action.children))
        else:
            yield action, markers


def enum_name(value):
    return getattr(value, "name", str(value))


def safe_number(value):
    return value if math.isfinite(value) else str(value)


def decode_vertex(data):
    xyzw = struct.unpack_from("=4f", data)
    result = {"clip": [safe_number(n) for n in xyzw]}
    if all(map(math.isfinite, xyzw)) and xyzw[3] != 0:
        result["ndc"] = [v / xyzw[3] for v in xyzw[:3]]
    return result


class Replay:
    def __init__(self, rd, controller, path, scratch):
        self.rd = rd
        self.c = controller
        self.filename = Path(path).name
        self.scratch = scratch
        self.actions = {}
        self.timings = None
        self.messages = {}
        self.textures = {str(t.resourceId): t for t in self.c.GetTextures()}
        self.names = {str(r.resourceId): r.name for r in self.c.GetResources()}
        self.structured = self.c.GetStructuredFile()
        for action, markers in walk_actions(self.c.GetRootActions()):
            for flag, kind in [
                (rd.ActionFlags.Drawcall, "draw"),
                (rd.ActionFlags.MeshDispatch, "mesh"),
                (rd.ActionFlags.Dispatch, "dispatch"),
            ]:
                if action.flags & flag:
                    self.actions[action.eventId] = (action, kind, markers)
                    break
        self._collect(self.c.GetFrameInfo().debugMessages)

    def _collect(self, messages):
        for m in messages:
            entry = {
                "event_id": m.eventId,
                "severity": enum_name(m.severity),
                "source": enum_name(m.source),
                "description": m.description[:2000],
            }
            self.messages[tuple(entry.values())] = entry

    def _select(self, event_id):
        if event_id not in self.actions:
            raise ValueError("Unknown draw or dispatch. Use list_drawcalls for event IDs.")
        self.c.SetFrameEvent(event_id, False)
        return self.c.GetPipelineState()

    def summary(self):
        info = self.c.GetAPIProperties()
        frame = self.c.GetFrameInfo().frameNumber
        return {
            "capture": self.filename,
            "api": enum_name(info.pipelineType),
            "frame": None if frame == 0xFFFFFFFF else frame,
            "draws": sum(k == "draw" for _, k, _ in self.actions.values()),
            "dispatches": sum(k == "dispatch" for _, k, _ in self.actions.values()),
            "mesh_dispatches": sum(k == "mesh" for _, k, _ in self.actions.values()),
            "textures": len(self.textures),
            "buffers": len(self.c.GetBuffers()),
            "degraded_replay": info.degraded,
            "timing_supported": self.rd.GPUCounter.EventGPUDuration in self.c.EnumerateCounters(),
        }

    def actions_list(self, timed):
        if timed and self.timings is None:
            counter = self.rd.GPUCounter.EventGPUDuration
            values = self.c.FetchCounters([counter]) if counter in self.c.EnumerateCounters() else []
            self.timings = {
                v.eventId: v.value.d * 1000
                for v in values
                if v.counter == counter and math.isfinite(v.value.d) and v.value.d >= 0
            }
        result = []
        for event, (a, kind, markers) in self.actions.items():
            item = {
                "event_id": event,
                "kind": kind,
                "name": a.GetName(self.structured)[:256],
                "marker": "/".join(markers)[-512:],
            }
            if kind == "draw":
                item.update(
                    indices_or_vertices=a.numIndices,
                    instances=a.numInstances if a.flags & self.rd.ActionFlags.Instanced else 1,
                )
            else:
                item.update(groups=list(a.dispatchDimension))
            if timed:
                item["gpu_ms"] = self.timings.get(event)
            result.append(item)
        return result

    def diagnostics(self):
        self._collect(self.c.GetDebugMessages())
        return list(self.messages.values())

    def pipeline(self, event_id):
        pipe = self._select(event_id)
        _, kind, _ = self.actions[event_id]
        stages = {
            "dispatch": ["Compute"],
            "mesh": ["Task", "Mesh", "Pixel"],
            "draw": ["Vertex", "Hull", "Domain", "Geometry", "Pixel"],
        }[kind]
        shaders = {}
        null = self.rd.ResourceId()
        for name in stages:
            stage = getattr(self.rd.ShaderStage, name)
            shader = pipe.GetShader(stage)
            if shader != null:
                shaders[name.lower()] = str(shader)
        messages = [
            {
                "stage": enum_name(m.stage),
                "text": m.message[:1500],
                "disassembly_line": m.disassemblyLine,
            }
            for m in pipe.GetShaderMessages()[:20]
        ]
        result = {"event_id": event_id, "shaders": shaders, "shader_messages": messages}
        if kind != "dispatch":
            vp = pipe.GetViewport(0)
            depth = pipe.GetDepthTarget().resource
            result.update(
                viewport_xywh=[safe_number(n) for n in (vp.x, vp.y, vp.width, vp.height)],
                color_targets={
                    str(i): str(t.resource)
                    for i, t in enumerate(pipe.GetOutputTargets())
                    if t.resource != null
                },
                depth_target=str(depth) if depth != null else None,
            )
        return result

    def shader(self, event_id, stage, file_index):
        pipe = self._select(event_id)
        binding = getattr(self.rd.ShaderStage, stage.title())
        refl = pipe.GetShaderReflection(binding)
        if refl is None:
            raise ValueError(f"No {stage} shader reflection at event {event_id}.")
        debug = refl.debugInfo
        files = debug.files
        result = {
            "event_id": event_id,
            "stage": stage,
            "resource_id": str(refl.resourceId),
            "entry_point": refl.entryPoint,
            "encoding": enum_name(refl.encoding),
            "debuggable": debug.debuggable,
            "debug_status": debug.debugStatus[:1000],
            "files": [Path(f.filename.replace("\\", "/")).name for f in files[:128]],
            "constant_blocks": [{"name": c.name, "bytes": c.byteSize} for c in refl.constantBlocks[:32]],
        }
        if files and file_index >= len(files):
            raise ValueError("Shader source file index out of range.")
        if files and files[file_index].contents:
            result.update(kind="source", file_index=file_index, text=files[file_index].contents)
        else:
            obj = (
                pipe.GetComputePipelineObject()
                if stage == "compute"
                else pipe.GetGraphicsPipelineObject()
            )
            result.update(kind="disassembly", text=self.c.DisassembleShader(obj, refl, ""))
        return result

    def texture_list(self):
        return [
            {
                "resource_id": key,
                "name": self.names.get(key, "")[:256],
                "width": t.width,
                "height": t.height,
                "depth": t.depth,
                "layers": t.arraysize,
                "mips": t.mips,
                "samples": t.msSamp,
                "format": t.format.Name(),
                "bytes": t.byteSize,
            }
            for key, t in self.textures.items()
        ]

    def preview(self, event_id, resource_id, mip, layer):
        self._select(event_id)
        texture = self.textures.get(resource_id)
        if texture is None:
            raise ValueError("Unknown resource_id. Copy the exact string from list_textures.")
        if mip >= texture.mips or layer >= texture.arraysize or texture.depth != 1:
            raise ValueError("Invalid mip/layer or unsupported volume texture.")
        if (max(1, texture.width >> mip) * max(1, texture.height >> mip)) > 16777216:
            raise ValueError("Preview exceeds 16 megapixels. Select a smaller mip.")
        save = self.rd.TextureSave()
        save.resourceId = texture.resourceId
        save.destType = self.rd.FileType.PNG
        save.mip = mip
        save.slice.sliceIndex = layer
        save.sample.sampleIndex = 0
        path = self.scratch / "preview.png"
        require_ok(self.c.SaveTexture(save, str(path)))
        try:
            return base64.b64encode(path.read_bytes()).decode("ascii")
        finally:
            path.unlink()

    def mesh(self, event_id, instance, count):
        pipe = self._select(event_id)
        action, kind, _ = self.actions[event_id]
        if kind != "draw" or instance >= max(1, action.numInstances):
            raise ValueError("Choose a vertex draw and a valid zero-based instance.")
        rd = self.rd
        refl = pipe.GetShaderReflection(rd.ShaderStage.Vertex)
        if not refl or not any(
            x.systemValue == rd.ShaderBuiltin.Position
            and x.compCount == 4
            and x.varType == rd.VarType.Float
            for x in refl.outputSignature
        ):
            raise ValueError("Mesh sampling requires a float4 vertex position output.")
        mesh = self.c.GetPostVSData(instance, 0, rd.MeshDataStage.VSOut)
        if mesh.vertexResourceId == rd.ResourceId() or mesh.vertexByteStride < 16 or not mesh.numIndices:
            raise ValueError(mesh.status or "No post-VS positions available.")
        n = min(mesh.numIndices, count)
        indices = range(n)
        if mesh.indexResourceId != rd.ResourceId():
            stride = mesh.indexByteStride
            fmt = {1: "B", 2: "H", 4: "I"}.get(stride)
            if not fmt:
                raise ValueError("Unsupported post-VS index format.")
            end = mesh.indexByteOffset + n * stride
            if end > 8 << 20:
                raise ValueError("Index range exceeds the 8 MiB sampling budget.")
            buf = self.c.GetBufferData(mesh.indexResourceId, 0, end)
            indices = struct.unpack_from(f"={n}{fmt}", buf, mesh.indexByteOffset)
        # One bounded contiguous read avoids repeated GPU stalls and avoids an
        # observed stale read with non-zero post-VS offsets on D3D11.
        valid = [
            i + mesh.baseVertex for i in indices if not (mesh.allowRestart and i == mesh.restartIndex)
        ]
        end = mesh.vertexByteOffset + max(0, max(valid, default=0)) * mesh.vertexByteStride + 16
        if end > 8 << 20:
            raise ValueError("Vertex range exceeds the 8 MiB sampling budget.")
        vertices = self.c.GetBufferData(mesh.vertexResourceId, 0, end)
        rows = []
        for idx in indices:
            if mesh.allowRestart and idx == mesh.restartIndex:
                rows.append({"restart": True})
                continue
            index = idx + mesh.baseVertex
            offset = index * mesh.vertexByteStride
            if offset < 0 or (mesh.vertexByteSize and offset + 16 > mesh.vertexByteSize):
                rows.append({"index": index, "error": "outside vertex buffer"})
                continue
            start = mesh.vertexByteOffset + offset
            data = vertices[start : start + 16]
            row = decode_vertex(data) if len(data) >= 16 else {"error": "incomplete position"}
            rows.append(dict(index=index, **row))
        return {
            "event_id": event_id,
            "instance": instance,
            "topology": enum_name(mesh.topology),
            "index_count": mesh.numIndices,
            "positions": rows,
        }


def serve(directory):
    import json
    import time

    import renderdoc as rd

    def respond(**data):
        temporary = directory / "result.tmp"
        temporary.write_text(json.dumps(data, allow_nan=False), encoding="utf8")
        temporary.replace(directory / "result.json")

    capture = rd.OpenCaptureFile()
    controller = None
    try:
        path = os.environ["RDMCP_CAPTURE"]
        require_ok(capture.OpenFile(path, "", None))
        status, controller = capture.OpenCapture(rd.ReplayOptions(), None)
        require_ok(status)
        replay = Replay(rd, controller, path, directory)
        methods = {
            fn.__name__: fn
            for fn in (
                replay.summary,
                replay.actions_list,
                replay.diagnostics,
                replay.pipeline,
                replay.shader,
                replay.texture_list,
                replay.preview,
                replay.mesh,
            )
        }
        request = directory / "request.json"
        while directory.exists() and not (directory / "stop").exists():
            if not request.exists():
                # A crashed client cannot leave a GPU worker behind forever.
                if time.time() - (directory / "heartbeat").stat().st_mtime > 180:
                    break
                time.sleep(0.03)
                continue
            message = json.loads(request.read_text(encoding="utf8"))
            request.unlink()
            try:
                respond(result=methods[message["method"]](**message["arguments"]))
            except Exception as exc:  # noqa: BLE001 - translate native errors at the RPC boundary
                respond(error=f"{type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001 - relay startup failures before exiting
        if directory.exists():
            respond(error=f"Could not replay capture: {exc}")
    finally:
        if controller is not None:
            controller.Shutdown()
        capture.Shutdown()


if "RDMCP_SCRATCH" in os.environ:
    try:
        serve(Path(os.environ["RDMCP_SCRATCH"]))
    finally:
        # qrenderdoc handles SystemExit here and skips opening the main window.
        raise SystemExit
