import argparse
import json
from contextlib import closing

from .demo import Demo
from .server import make_server, rank_actions
from .worker import Worker


def main():
    parser = argparse.ArgumentParser(description="Serve one RenderDoc capture over MCP stdio.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capture", metavar="FILE.rdc", help="local trusted capture")
    mode.add_argument("--demo", action="store_true", help="offline recording of the triangle example")
    parser.add_argument("--qrenderdoc", help="path to the RenderDoc UI executable")
    parser.add_argument(
        "--timeout", type=int, default=90, help="seconds per replay request (default 90)"
    )
    parser.add_argument(
        "--check", action="store_true", help="print summary and top draws as JSON, then exit"
    )
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    try:
        backend = Demo() if args.demo else Worker(args.capture, args.qrenderdoc, args.timeout)
        with closing(backend):
            if args.check:
                actions = backend.read("actions_list", timed=True)
                print(
                    json.dumps(
                        dict(
                            demo=backend.demo,
                            **backend.read("summary"),
                            slowest_draws=rank_actions(actions, "gpu", "draw", 0, 5),
                        ),
                        indent=2,
                    )
                )
            else:
                make_server(backend).run(transport="stdio")
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
