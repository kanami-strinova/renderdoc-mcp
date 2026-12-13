# renderdoc-mcp

Investigate one RenderDoc frame from an MCP client. Find expensive draws, compare post-transform positions, inspect shader source and see render targets at a specific event.

The server uses **RenderDoc's own Python interpreter** through `qrenderdoc --python`. A standard RenderDoc installation is enough for replay. The included recording also works on machines without RenderDoc or a GPU.

[简体中文](#中文快速上手)

## Try a missing triangle

```sh
git clone https://github.com/kanami-strinova/renderdoc-mcp.git
cd renderdoc-mcp
python -m pip install .
renderdoc-mcp --demo --check
```

Use Python 3.10 or newer, preferably in a virtual environment. The check prints JSON and exits. To talk to the server, add this entry to a client that accepts `mcpServers` configuration. Use the absolute path to the installed command if your client runs with a different PATH.

```json
{
  "mcpServers": {
    "renderdoc": {
      "command": "renderdoc-mcp",
      "args": ["--demo"]
    }
  }
}
```

**Try this prompt**

> Two draws target the same texture. Why does the second draw add no pixels? Compare the render targets and post-VS coordinates, then cite the shader lines that explain the result.

The demo replays **recorded tool data** from [a small D3D11 program](examples/triangle.cpp). Both draws write to `ResourceId::35`. Only the first triangle reaches the viewport.

| Evidence | Event 7 | Event 9 |
| --- | --- | --- |
| Vertex entry point | `vertex` | `clipped` |
| Normalized X coordinates | −0.75, 0, 0.75 | 1.25, 2, 2.75 |
| Pixels changed by draw | Visible triangle | None |

The second entry point adds `2.0 * pos.w` to X on line 8, moving every vertex past the right clip plane. The recorded PNGs are identical. This is a reproducible investigation with known evidence. An arbitrary capture may lack source, counters or other data needed for a diagnosis.

## Open a real frame

1. Install [RenderDoc](https://renderdoc.org/builds). Open the UI once, handle any first-run dialogs and verify that the capture replays on this machine. Close the UI.
2. Run a one-shot check on a **trusted** capture.

```powershell
renderdoc-mcp --capture "C:\captures\frame.rdc" --qrenderdoc "C:\Program Files\RenderDoc\qrenderdoc.exe" --check
```

3. In your MCP configuration, replace the demo arguments with the following array.

```json
["--capture", "C:/captures/frame.rdc", "--qrenderdoc", "C:/Program Files/RenderDoc/qrenderdoc.exe"]
```

The executable is optional if `qrenderdoc` is on PATH or installed in the default Windows location. On Linux use the local executable and capture paths in a graphical desktop session. The worker uses a Qt application, so a display may be required. Windows and D3D11 with RenderDoc 1.47 were tested locally. Other platforms and replay APIs remain unverified.

The server uses stdio. With no `--check` flag it waits for a client. The first tool call starts a worker. It keeps the capture open and serializes queries until the server exits. The default timeout per worker request is 90 seconds. Set `--timeout 180` for large captures and adjust your client's timeout as needed.

## Tools

| Tool | Useful arguments | What you get |
| --- | --- | --- |
| `capture_summary` | None | Graphics API, frame number when available, resource counts, timing support |
| `list_drawcalls` | `order="gpu", kind="draw"` | Replay times in ms, markers, event IDs, counts. Also lists dispatches and mesh draws |
| `debug_messages` | Optional `event_id` | Captured validation messages and accumulated replay diagnostics |
| `inspect_pipeline` | `event_id` | Shader IDs, render targets, viewport and shader messages |
| `inspect_shader` | `event_id, stage="vertex"` | Numbered source, debug status, constant block sizes and disassembly fallback |
| `list_textures` | Optional `search` | Resource IDs, names, dimensions, format and byte size |
| `preview_texture` | `event_id, resource_id, mip=0, layer=0` | PNG after the event, scaled to fit 1024 × 1024 |
| `mesh_positions` | `event_id, instance=0, count=12` | Post-VS clip-space positions and normalized device coordinates |

- List tools return `next_offset` for pagination. Use `file_index`, `start_line` and `line_count` for shader pages. Long lines are clipped to 2,000 characters.
- Timings measure local GPU replay, cached per worker. Hardware and drivers affect results. Missing values stay null. Very short draws can measure zero.
- Source requires available shader debug information. RenderDoc can only show shaders present in the capture. A shader that failed to compile may never appear there.
- Mesh sampling reads the first 48 positions at most, for one instance and view 0, with a float4 position output. Each sampled buffer read is capped at 8 MiB. Geometry and tessellation stages can change positions later.
- Previews use sample 0, one non-volume layer and a 16-megapixel input limit. Select a smaller mip for larger textures. Pixel previews depend on RenderDoc's PNG conversion.

## Privacy and trust

Choose the capture at startup. Tools cannot switch files, run arbitrary Python or write to caller-supplied paths. The server uses a local temporary directory to exchange replay results and image data with its worker. RenderDoc itself can create normal application settings, logs and caches.

Use captures you trust. Replay invokes native graphics drivers. Shader source, texture contents, debug messages and filenames may contain proprietary data. Your MCP client can send tool results to its model provider. Review that client's settings before exposing a private frame.

## Tests

```sh
python -m unittest discover -s tests -v
```

The offline tests include an actual MCP stdio handshake, all eight tools, PNG decoding, malformed arguments, indexed mesh decoding and unsupported GPU counters. A separate live test runs when `TRIANGLE_CAPTURE` is set.

To reproduce the recording on Windows with MinGW, a D3D11-capable GPU and the official 64-bit RenderDoc distribution containing `renderdoc_app.h`, run these commands in PowerShell from the repository root.

```powershell
$rd = "C:\Program Files\RenderDoc"
g++ -std=c++17 "-I$rd" examples/triangle.cpp -o triangle.exe -ld3d11 -ld3dcompiler
.\triangle.exe "$rd\renderdoc.dll"
$env:TRIANGLE_CAPTURE = (Resolve-Path .\triangle_capture.rdc).Path
$env:QRENDERDOC = "$rd\qrenderdoc.exe"
python -m unittest discover -s tests -v
```

Run `python -m examples.record $env:TRIANGLE_CAPTURE --qrenderdoc $env:QRENDERDOC` to print the corresponding JSON. The raw capture stays local. Event IDs, resource IDs and timings can vary between recordings.

## How it works

The [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) hosts the tools. [worker.py](renderdoc_mcp/worker.py) launches [replay.py](renderdoc_mcp/replay.py) in the [RenderDoc pre-UI script runner](https://github.com/baldurk/renderdoc/blob/v1.x/qrenderdoc/Code/qrenderdoc.cpp). This lets the MCP host and RenderDoc use different Python versions. See the upstream [RenderDoc Python examples](https://github.com/baldurk/renderdoc/tree/v1.x/docs/python_api/examples) for details on actions, shader reflection and mesh output.

Independent project. MIT license. RenderDoc is distributed separately.

## 中文快速上手

使用 Python 3.10+ 安装本项目，运行 `renderdoc-mcp --demo --check` 即可离线检查示例。按上方 MCP 配置接入客户端后，可以问「为什么第二次绘制没有增加像素？请对比两次绘制的顶点坐标，列出对应的着色器行号」。示例第 9 号事件中，顶点着色器第 8 行把所有顶点都移到了右裁剪面外。

检查自己的帧时先用 RenderDoc 打开可信的抓帧，确认本机能回放，再将参数换成 `--capture` 和文件的绝对路径。缺少调试信息时可能只能看到反汇编。工具在本地回放，接入的 AI 客户端可能会把贴图、源码等结果发给模型服务商，请先确认项目保密要求。
