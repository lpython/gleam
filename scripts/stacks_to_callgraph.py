#!/usr/bin/env python3
"""
Convert a flamegraph SVG → graphify-compatible call graph JSON.

Each <g> element in an inferno SVG has:
  - a <title> like "function_name (N samples, X.XX%)"
  - a <rect> with x, y, width attributes (y encodes stack depth,
    x+width encodes time slice — child frames are horizontally contained
    within their parent's x range)

We reconstruct caller→callee edges by nesting: a frame at depth D is a
callee of the frame at depth D-1 whose x-range contains it.

Usage:
    python3 scripts/stacks_to_callgraph.py <flamegraph.svg> <output.json>
"""

import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

KEEP_PREFIXES = (
    "gleam",
    "compiler_core",
    "compiler_cli",
    "compiler_wasm",
    "language_server",
    "hexpm",
    "pretty_arena",
)

SAMPLE_RE = re.compile(r"\((\d+) samples?,")


def is_relevant(name: str) -> bool:
    return any(name.startswith(p) for p in KEEP_PREFIXES)


def short_label(name: str) -> str:
    parts = name.split("::")
    return "::".join(parts[-2:]) if len(parts) >= 2 else name


def parse_svg(path: Path):
    tree = ET.parse(path)
    root = tree.getroot()
    ns = {"svg": "http://www.w3.org/2000/svg"}

    # Collect all frame groups: (x, width, depth_y, name, samples)
    frames = []
    SVG = "http://www.w3.org/2000/svg"
    frames_elem = None
    for elem in root.iter():
        if elem.get("id") == "frames":
            frames_elem = elem
            break

    if frames_elem is None:
        print("Could not find #frames group in SVG", file=sys.stderr)
        sys.exit(1)

    SVG = "http://www.w3.org/2000/svg"
    for g in frames_elem:
        title = g.find(f"{{{SVG}}}title")
        rect  = g.find(f"{{{SVG}}}rect")
        if title is None or rect is None:
            continue

        raw = title.text or ""
        # Title format: "function name (N samples, X%)"
        paren = raw.rfind(" (")
        name = raw[:paren].strip() if paren != -1 else raw.strip()

        m = SAMPLE_RE.search(raw)
        samples = int(m.group(1)) if m else 0

        try:
            x = float(rect.get("x", "0").rstrip("%"))
            y = float(rect.get("y", "0").rstrip("%"))
            w = float(rect.get("width", "0").rstrip("%"))
        except ValueError:
            continue

        frames.append((x, w, y, name, samples))

    # Sort by depth (y descending in SVG = shallower in stack) then by x
    # In inferno SVGs, smaller y = higher on screen = shallower in stack
    frames.sort(key=lambda f: (f[2], f[0]))

    return frames


def build_call_graph(frames):
    # Group frames by depth (y value)
    by_depth: dict[float, list] = defaultdict(list)
    for frame in frames:
        by_depth[frame[2]].append(frame)

    depths = sorted(by_depth.keys())  # ascending y = deeper in screen = shallower in stack?
    # In inferno: y increases downward, row 0 (top of svg body) = deepest frame,
    # bottom row = "all" / root. Actually inferno puts root at bottom, so
    # lower y value = deeper call (further from root).
    # We want caller→callee: shallower (larger y) calls deeper (smaller y).

    node_samples: dict[str, int] = defaultdict(int)
    edge_samples: dict[tuple[str, str], int] = defaultdict(int)

    # Accumulate node weights for all frames
    for (x, w, y, name, samples) in frames:
        if is_relevant(name) and samples > 0:
            node_samples[name] += samples

    # Build edges: for each frame at depth D, find containing frame at depth D-1
    # "containing" = parent's x <= child's x and parent's x+width >= child's x+width
    for i, d in enumerate(depths):
        if i == 0:
            continue
        parent_depth = depths[i - 1]
        parents = by_depth[parent_depth]
        children = by_depth[d]

        for (cx, cw, cy, cname, csamples) in children:
            if csamples == 0:
                continue
            # Find parent whose x-range contains this child
            for (px, pw, py, pname, psamples) in parents:
                if px <= cx and (px + pw) >= (cx + cw - 0.01):
                    if is_relevant(pname) and is_relevant(cname) and pname != cname:
                        edge_samples[(pname, cname)] += csamples
                    break

    return node_samples, edge_samples


def main():
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <flamegraph.svg> <output.json>")
        sys.exit(1)

    svg_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])

    if not svg_path.exists():
        print(f"Error: {svg_path} not found")
        sys.exit(1)

    print(f"Parsing {svg_path} ...")
    frames = parse_svg(svg_path)
    print(f"  {len(frames)} total frames in SVG")

    node_samples, edge_samples = build_call_graph(frames)

    nodes = [
        {
            "id": name,
            "label": short_label(name),
            "type": "function",
            "source": "dynamic",
            "weight": w,
        }
        for name, w in sorted(node_samples.items(), key=lambda x: -x[1])
    ]

    edges = [
        {
            "source": src,
            "target": dst,
            "type": "calls",
            "confidence": "EXTRACTED",
            "weight": w,
        }
        for (src, dst), w in sorted(edge_samples.items(), key=lambda x: -x[1])
    ]

    graph = {"nodes": nodes, "edges": edges}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(graph, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"  {len(nodes)} relevant nodes, {len(edges)} edges")
    if nodes:
        print("\nTop 10 hottest functions:")
        for n in nodes[:10]:
            print(f"  {n['weight']:>5}  {n['label']}")
    print(f"\nWritten → {out_path}")


if __name__ == "__main__":
    main()
