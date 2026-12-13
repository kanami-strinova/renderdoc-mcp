"""Re-record the bundled demo from a fresh examples/triangle.cpp capture."""

import argparse
import json
from contextlib import closing

from renderdoc_mcp.worker import Worker


def record(worker):
    summary = worker.read("summary")
    actions = worker.read("actions_list", timed=True)
    textures = worker.read("texture_list")
    assert summary["api"] == "D3D11" and len(actions) == 2 and len(textures) == 1
    events = {}
    for action in actions:
        eid = action["event_id"]
        events[eid] = {
            "pipeline": worker.read("pipeline", event_id=eid),
            "shader": {
                stage: worker.read("shader", event_id=eid, stage=stage, file_index=0)
                for stage in ("vertex", "pixel")
            },
            "mesh": worker.read("mesh", event_id=eid, count=3, instance=0),
            "preview": worker.read(
                "preview", event_id=eid, resource_id=textures[0]["resource_id"], mip=0, layer=0
            ),
        }
    return {
        "summary": summary,
        "actions_list": actions,
        "texture_list": textures,
        "diagnostics": worker.read("diagnostics"),
        "events": events,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture")
    parser.add_argument("--qrenderdoc")
    args = parser.parse_args()
    with closing(Worker(args.capture, args.qrenderdoc)) as backend:
        print(json.dumps(record(backend), indent=2))
