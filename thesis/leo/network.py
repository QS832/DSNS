"""The network: orbits, ground stations, and which links exist right now.

Each satellite has four lasers:
  - forward and backward, to the same two satellites in its own orbit, always
  - one on its left and one on its right, which pick a partner in another orbit and change over time

The side links come from any DSNS ISLHelper. NearestSideLinks below is the default. For the classic fixed grid, use
WalkerISLHelper(orbits, per_orbit, intra_layer_links=False, inter_layer_links=0).
"""
from collections import Counter, defaultdict
from math import ceil

import numpy as np

from dsns.constellation import (AdHocISLHelper, GroundConstellation, NullISLHelper, WalkerConstellation,
                                WalkerISLHelper)
from dsns.helpers import EARTH_RADIUS, IDHelper
from dsns.multiconstellation import GroundILLHelper, MultiConstellation

EARTH_TURN = 86164.0  # seconds


def link(a, b):
    """A link has no direction, so (3, 4) and (4, 3) are stored the same way."""
    return (a, b) if a < b else (b, a)


class NearestSideLinks(AdHocISLHelper):
    """Each side laser keeps its partner while in range, then takes the nearest free satellite on that side.

    AdHocISLHelper finds the satellites in range. On its own it does not fit four lasers: its max_links only counts
    the links a satellite picks itself (others can add more), it does not know left from right, it may pick
    satellites in the same orbit, and it starts again every time instead of keeping partners.

    It remembers the current links, so every network needs its own NearestSideLinks.
    """

    def __init__(self, per_orbit, max_km=1500.0):
        super().__init__(max_range=max_km * 1e3, max_links=None, min_altitude=None)
        self.per_orbit = per_orbit
        self.current = set()

    def get_isls(self, satellites, positions):
        in_range = {link(a, b) for a, b in super().get_isls(satellites, positions)}
        pairs = np.array(sorted(in_range), dtype=int).reshape(-1, 2)
        orbit_of = np.arange(len(positions)) // self.per_orbit
        a, b = pairs[orbit_of[pairs[:, 0]] != orbit_of[pairs[:, 1]]].T
        # Which side is the partner on? +1 = left of the flight direction, -1 = right.
        # The next satellite in the orbit is straight ahead, so it gives the flight direction.
        ahead = np.roll(positions.reshape(-1, self.per_orbit, 3), -1, axis=1).reshape(-1, 3)
        left = np.cross(positions, ahead)
        gap = positions[b] - positions[a]
        side_a = np.sign((gap * left[a]).sum(axis=1)).astype(int)
        side_b = np.sign((-gap * left[b]).sum(axis=1)).astype(int)
        length = np.linalg.norm(gap, axis=1)

        options = [(link(int(x), int(y)) not in self.current, d, int(x), int(y), int(sx), int(sy))
                   for x, y, d, sx, sy in zip(a, b, length, side_a, side_b)]
        busy, chosen = set(), set()
        for _, _, x, y, sx, sy in sorted(options):  # links we already have first, then the shortest
            if (x, sx) not in busy and (y, sy) not in busy:
                busy |= {(x, sx), (y, sy)}
                chosen.add(link(x, y))
        self.current = chosen
        return sorted(chosen)


class LeoNetwork(MultiConstellation):
    """Satellites are 0 .. n_sats-1, ground stations come after them.

    graph[a][b]  latency (s) of every link that should exist now. Orbits are predictable, so every node may use this.
    down         links that have failed. Nobody may use this directly: the routing scheme decides who knows what.
    start_time   where in their orbits the satellites are (and how far the Earth has turned) when the simulation is at
                 second 0. Only positions use it: failures, traffic and updates still count from 0.
    """

    def __init__(self, orbits, per_orbit, altitude_km, inclination, ground, side_links,
                 raan_arc=360.0, phase_offset=0.0, min_elevation=25.0, relink_every=10, start_time=0.0):
        super().__init__()
        self.start_time = start_time
        ids = IDHelper()
        self.orbits, self.per_orbit, self.n_sats = orbits, per_orbit, orbits * per_orbit
        self.space = WalkerConstellation(
            name="sat", num_planes=orbits, sats_per_plane=per_orbit, inclination=inclination,
            semi_major_axis=EARTH_RADIUS + altitude_km * 1e3, eccentricity=0.0, ascending_node_arc=raan_arc,
            phase_offset=phase_offset, id_helper=ids,
            isl_helper=WalkerISLHelper(orbits, per_orbit, intra_layer_links=True, inter_layer_links=None))
        stations = GroundConstellation(
            name="ground", ground_station_positions=np.array([[lat, lon, 0.0] for lat, lon in ground.values()]),
            host_radius=EARTH_RADIUS, rotation_period=EARTH_TURN, isl_helper=NullISLHelper(), id_helper=ids)
        self.add_constellation(self.space)
        self.add_constellation(stations)
        self.add_ill_helper(GroundILLHelper(stations.satellites.ids, self.space.satellites.ids, min_elevation))

        self.stations = dict(zip(range(self.n_sats, self.n_sats + len(ground)), ground))  # number -> city
        self.orbit_of = np.arange(self.n_sats) // per_orbit
        self.side_links, self.relink_every = side_links, relink_every
        self.sides, self.graph, self.down = set(), {}, set()
        self.link_layer = None    # set by simulate.run(), see links.py
        self.hop_time = 0.0       # seconds to put one message on a link, set by simulate.run()
        self.failures = None      # set by the experiment, see failures.py
        self.segment_map = None   # set by the experiment if border satellites can change, see segments.py
        self.version = 0          # goes up when the side links change
        self.changes = Counter()  # how often side links came and went
        self.second = -1
        self.update(0.0)

    def update(self, time):
        """Called by DSNS whenever the clock moves. Works second by second, so that every routing scheme
        sees exactly the same links and failures, whatever moments it happens to ask about."""
        for second in range(self.second + 1, ceil(time) + 1):
            if second % self.relink_every == 0:
                self._choose_side_links(second)
            if self.failures:
                self.down = self.failures.step(self, second)
            if self.segment_map:
                self.segment_map.step(self, second)
            self.second = second
        super().update(time)
        planned = self.isls + self.ills
        self.graph = defaultdict(dict)
        for (a, b), delay in zip(planned, self.get_delays_batch(planned).tolist()):
            self.graph[a][b] = self.graph[b][a] = delay
        self.links = [(a, b) for a, b in planned if link(a, b) not in self.down]

    def update_positions(self, time):
        """Called by DSNS: satellites and ground stations."""
        super().update_positions(time + self.start_time)

    def move_satellites(self, second):
        """Satellites only, for decisions at a whole second before DSNS updates the rest."""
        self.space.update_positions(float(second + self.start_time))

    def update_links(self, time):
        super().update_links(time)
        self.isls = self.isls + sorted(self.sides)

    def _choose_side_links(self, second):
        self.move_satellites(second)
        new = {link(a, b) for a, b in self.side_links.get_isls(self.space.satellites, self.space.satellite_positions)}
        if new != self.sides:
            if second > 0:
                self.changes.update(new=len(new - self.sides), lost=len(self.sides - new))
            self.sides, self.version = new, self.version + 1

    def sat_links(self):
        """All satellite-to-satellite links that should exist now, in a fixed order."""
        own_orbit = [link(a, b) for a, b in self.space.isls]
        return sorted(set(own_orbit) | self.sides)

    def is_up(self, a, b):
        return b in self.graph[a] and link(a, b) not in self.down

    def has_link(self, a, b):
        """DSNS's link actors ask this for every segment. DSNS's own version searches the whole list of links."""
        return self.is_up(a, b)

    def is_station(self, node):
        return node >= self.n_sats

    def name(self, node):
        return self.stations.get(node, str(node))
