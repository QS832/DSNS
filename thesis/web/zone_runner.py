"""Runs inside the browser: DSNS's WebRunner, with our network, zones and routing. See thesis/visualize.py.

The network, the zones, the border satellites and the routers are the thesis code itself, unchanged. Only follow() is
new: it asks the router what to do at every hop, as ForwardingActor in leo/simulate.py does, but with the satellites
standing still. A message takes about 0.1 s, so they hardly move in that time.
"""
import concurrent.futures
import importlib
import json
import sys
from itertools import groupby
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np

from dsns.helpers import EARTH_RADIUS
from dsns.web_visualizer.runner import WebRunner, _planet_rotation

if sys.platform == "emscripten":
    # Two things do not exist in a browser. They are only imported, never used here. None() would be an error, so it
    # cannot go wrong silently: processes (05_yanev.py --jobs), and networkit (DSNS's own lookahead routing).
    concurrent.futures.ProcessPoolExecutor = None
    for name, contents in {"networkit": ["Graph"], "networkit.distance": ["Dijkstra"], "networkit.graphtools": [],
                           "networkit.dynamics": ["GraphDifference", "GraphEventType"]}.items():
        sys.modules[name] = ModuleType(name)
        for thing in contents:
            setattr(sys.modules[name], thing, None)
    sys.modules["networkit"].graphtools = sys.modules["networkit.graphtools"]
yanev = importlib.import_module("05_yanev")  # a name that starts with a digit cannot be imported the normal way

from leo.failures import RandomLinks
from leo.links import LtpLinks
from leo.network import EARTH_TURN
from leo.paths import PathFinder
from leo.routing import WAIT, Ask, SegmentRouting
from leo.segments import SegmentMap
from leo.simulate import make_packet

UPDATE, REPLACE = 10, 5   # seconds: planned updates, and replacement after being cut off, as in the attack experiment
SIZE = 10_000             # bytes, the default of 05_yanev.py
MAX_LOOPS = 20            # as in ForwardingActor
MODES = ["segment", "segment-direct"]
PAIRS = [("New York", "Santiago"), ("Delft", "Sydney"), ("Sydney", "New York"), ("Los Angeles", "Santiago"),
         ("Nairobi", "Tokyo"), ("Santiago", "Tokyo")]
_zones = {}               # zones made before: k-medoids takes a few seconds in a browser


def follow(net, router, source, destination):
    """The way of one message right now: its nodes, the questions it needed, and the time in seconds."""
    packet = make_packet(source, destination, "ping", SimpleNamespace(size=SIZE))
    router.start(net, packet)
    node, path, asks, time = source, [source], [], 0.0
    packet.visited[source] += 1
    while node != destination:
        action = router.step(net, node, packet)
        while isinstance(action, Ask):
            asks.append((node, action.border, action.delay, action.answered))
            time += action.delay
            action = (router.answer if action.answered else router.step)(net, node, packet)
        if action == WAIT:
            return path, asks, time, "waits for a broken link"
        following = packet.route.pop(0)
        time += net.graph[node][following] + net.hop_time
        node = following
        path.append(node)
        packet.visited[node] += 1
        if sum(packet.visited.values()) - len(packet.visited) > MAX_LOOPS:
            return path, asks, time, "goes round in circles"
    return path, asks, time, ""


class ZoneRunner(WebRunner):
    def _build_preset(self):
        """The "preset" holds our choices: way of zoning/number of zones/sides/borders/broken %/mode/trip."""
        kind, zones, sides, borders, broken, mode, trip = self.preset.split("/")
        self.network = f"{kind}/{zones}/{sides}/{borders}/{broken}"  # so that the page knows which choice a state belongs to
        settings = json.loads((Path(__file__).parent / "zone_settings.json").read_text())
        self.start_time = settings["start"]
        self.net = yanev.starlink_like(sides, self.start_time)
        self.net.link_layer = LtpLinks()
        self.net.hop_time = self.net.link_layer.sending_time(SIZE)
        segmenter = yanev.SEGMENTERS[kind](int(zones), int(borders))
        key = kind, int(zones), sides, int(borders)
        if key not in _zones:
            _zones[key] = segmenter.split(self.net)
        self.map = SegmentMap(segmenter, _zones[key], UPDATE, REPLACE)
        self.net.segment_map = self.map
        if int(broken):
            self.net.failures = RandomLinks(int(broken) / 100, seed=settings["seed"])
            self.net.down = self.net.failures.step(self.net, 0)  # the network has done second 0 already
        self.routers = {mode: SegmentRouting(PathFinder(), self.map, direct=mode == "segment-direct") for mode in MODES}
        self.numbers = {city: n for n, city in self.net.stations.items()}
        self.choose(mode, trip)

        self.multi_constellation = self.net
        self.planets.append({"name": "earth", "radius": EARTH_RADIUS * self.space_scale, "rotation_period": EARTH_TURN,
                             "color": [107 / 255, 147 / 255, 214 / 255], "texture": "assets/1k_earth_daymap.jpg"})

    def choose(self, mode, trip):
        self.mode, self.trip = mode, PAIRS[int(trip)]

    def step(self, t):
        state = super().step(t)
        net, segments = self.net, self.map.current
        # DSNS turns the Earth from second 0. Our orbits start at start_time, so the Earth has to be there too
        state["planets"][0]["rotation"] = _planet_rotation(t + self.start_time, EARTH_TURN)
        state["num_ills"] = 0  # links to the ground are only drawn where the message uses them

        member = np.array(segments.member)
        links = self._isls_buf[:2 * state["num_isls"]].reshape(-1, 2)
        down = np.array([((a, b) if a < b else (b, a)) in net.down for a, b in links.tolist()], dtype=bool)
        crosses = member[links[:, 0]] != member[links[:, 1]]
        orbit = net.orbit_of
        state["zone"] = np.concatenate([member, np.full(len(net.stations), -1)]).astype(np.int32)
        state["link_kind"] = np.where(down, 2, crosses).astype(np.int32)  # 0 inside a zone, 1 between zones, 2 broken
        # Every border satellite with the two zones it was chosen for: satellite, zone, zone, satellite, ...
        state["borders"] = np.array([(s, a, b) for (a, b), sats in sorted(segments.borders.items()) for s in sats],
                                    dtype=np.int32).ravel()

        source, destination = (self.numbers[city] for city in self.trip)
        results = {}
        for mode, router in self.routers.items():
            path, asks, seconds, problem = follow(net, router, source, destination)
            results[mode] = {
                "ms": round(float(seconds) * 1e3, 1), "hops": len(path) - 1, "problem": problem,
                "zones": "".join("ABCDEFGHIJKL"[zone] for zone, _ in groupby(member[n] for n in path if n < net.n_sats)),
                "through": [int(n) for n in path if n in segments.border_sats],
                "asks": [[int(a), int(b), round(float(d) * 1e3, 1), bool(ok)] for a, b, d, ok in asks]}
            if mode == self.mode:
                state["route"] = np.array(path, dtype=np.int32)
                state["asks"] = np.array([(a, b) for a, b, _, _ in asks], dtype=np.int32).ravel()
        same_orbit = int((crosses & (orbit[links[:, 0]] == orbit[links[:, 1]])).sum())
        state["info"] = json.dumps({  # as text: DSNS's worker only copies a few levels deep
            "network": self.network, "mode": self.mode, "results": results, "sizes": np.bincount(member).tolist(),
            "borders": len(segments.borders), "border_sats": len(segments.border_sats),
            "between": int(crosses.sum()), "between_same_orbit": same_orbit, "new_borders": int(self.map.new_borders()),
            "per_orbit": net.per_orbit, "trip": list(self.trip), "stations": [[int(n), city] for n, city in net.stations.items()]})
        return state
