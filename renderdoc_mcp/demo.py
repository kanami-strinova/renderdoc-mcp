"""Offline playback of the recorded two-draw triangle example."""

import json
from copy import deepcopy
from pathlib import Path


class Demo:
    demo = True

    def __init__(self):
        self.data = json.loads(Path(__file__).with_name("triangle.json").read_text(encoding="utf8"))

    def read(self, method, **args):
        if "event_id" not in args:
            rows = deepcopy(self.data[method])
            if method == "actions_list" and not args["timed"]:
                for row in rows:
                    row.pop("gpu_ms", None)
            return rows
        event = self.data["events"].get(str(args["event_id"]))
        if not event:
            raise ValueError("Unknown draw in this recording. Use list_drawcalls for event IDs.")
        value = deepcopy(event[method])
        if method == "shader":
            if args["file_index"] or args["stage"] not in value:
                raise ValueError("Demo shaders use vertex or pixel and file_index 0.")
            return value[args["stage"]]
        if method == "mesh":
            if args["instance"]:
                raise ValueError("Demo draws contain one instance.")
            value["positions"] = value["positions"][: args["count"]]
        if method == "preview" and (
            args["mip"]
            or args["layer"]
            or args["resource_id"] != self.data["texture_list"][0]["resource_id"]
        ):
            raise ValueError("Use the demo texture from list_textures with mip 0, layer 0.")
        return value

    def close(self):
        pass
