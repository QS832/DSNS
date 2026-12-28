"""Dividing the satellites into segments, and choosing the border satellites between them.

To try another way of segmenting, write a class with an assign() method that gives every satellite a segment number.
Everything else (borders, routing, failures) keeps working. KMedoids and Stripes below are two examples.
"""
from abc import ABC, abstractmethod
from collections import defaultdict

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra


def all_latencies(net):
    """Latency between every pair of satellites, at the current positions, with nothing broken."""
    a, b = np.array(net.sat_links()).T
    positions = net.space.satellite_positions
    delays = np.linalg.norm(positions[a] - positions[b], axis=1) / net.speed_of_light
    return dijkstra(csr_matrix((delays, (a, b)), shape=(net.n_sats, net.n_sats)), directed=False)


class Segments:
    """Who is in which segment, and who guards each border, at one moment."""

    def __init__(self, member, borders, retiring=None):
        self.member = member    # member[sat] = segment number
        self.borders = borders  # borders[(segment, segment)] = [border satellites, the longest serving first]
        self.retiring = retiring or {}   # retiring[old border satellite] = the segments it still knows about
        self.inside = defaultdict(set)   # inside[segment] = its satellites
        for sat, segment in enumerate(member):
            self.inside[segment].add(sat)
        self.serves = defaultdict(set)   # serves[border satellite] = the segments it knows about
        self.guards = defaultdict(list)  # guards[segment] = its border satellites
        for pair, sats in borders.items():
            for sat in sats:
                for segment in pair:
                    self.serves[sat].add(segment)
                    if sat not in self.guards[segment]:
                        self.guards[segment].append(sat)
        self.border_sats = set(self.serves)
        # A retiring one helps messages that are still on their way to it, but nobody picks it any more
        for sat, segments in self.retiring.items():
            self.serves[sat] |= segments

    def primary(self):
        """One border satellite of every border: the first."""
        return {sats[0] for sats in self.borders.values()}


class Segmenter(ABC):
    def __init__(self, borders_per_pair=1):
        self.borders_per_pair = borders_per_pair

    @abstractmethod
    def assign(self, net, latency):
        """Return a list with the segment number of every satellite."""

    def split(self, net):
        latency = all_latencies(net)
        member = [int(s) for s in self.assign(net, latency)]
        return Segments(member, self.pick_borders(net, member))

    def pick_borders(self, net, member, keep=None, drop=(), avoid=()):
        """Choose the border satellites of every pair of segments that touch.

        keep:  the current ones. They stay for as long as they have a link into the other segment.
        drop:  current ones that have to go anyway.      avoid: satellites that must not be appointed.
        """
        candidates = defaultdict(set)  # satellites with a direct link into the other segment
        for a, b in net.sat_links():
            if member[a] != member[b]:
                candidates[tuple(sorted((member[a], member[b])))] |= {a, b}
        kept = {pair: [s for s in (keep or {}).get(pair, []) if s in sats and s not in drop]
                for pair, sats in candidates.items()}
        taken = {s for sats in kept.values() for s in sats}
        borders, latency = {}, None
        for pair in sorted(candidates):
            chosen = kept[pair]
            if len(chosen) < self.borders_per_pair:
                if latency is None:  # slow, so only when somebody has to be replaced
                    latency = all_latencies(net)
                free = candidates[pair] - taken - set(drop) - set(avoid)
                chosen = self._add_borders(latency, np.array(member), pair, free, chosen)
                taken |= set(chosen)
            if chosen:
                borders[pair] = chosen
        return borders

    def _add_borders(self, latency, member, pair, free, chosen):
        both = np.flatnonzero(np.isin(member, pair))
        # Closeness centrality: the smaller the total latency to everybody in both segments, the better
        ranked = sorted(free, key=lambda s: latency[s, both].sum())
        chosen = list(chosen) or ranked[:1]
        # Extra border satellites: from the better half, each time the one furthest from those we already have.
        # (Our choice. The paper has one per pair. The next most central ones would all sit side by side.)
        pool = ranked[:max(self.borders_per_pair, len(ranked) // 2)]
        while len(chosen) < self.borders_per_pair:
            rest = [s for s in pool if s not in chosen]
            if not rest:
                break
            chosen.append(max(rest, key=lambda s: latency[s, chosen].min()))
        return chosen


class SegmentMap:
    """The segments during one simulation. The segments stay, the border satellites can change:

    update_every   planned: every so many seconds, replace border satellites that no longer have a link into the
                   other segment. Orbits are predictable, so the ground could upload this schedule. 0 = never.
    replace_after  unplanned: replace a border satellite that has had no working satellite link for this many
                   seconds. 0 = never.

    A new border satellite knows all failures at once: we assume it was prepared before it took over.
    It keeps the state of one simulation, so make a new one for every run.
    """

    def __init__(self, segmenter, start, update_every=0, replace_after=0):
        self.segmenter, self.current = segmenter, start
        self.update_every, self.replace_after = update_every, replace_after
        self.version = 0       # goes up with every change
        self.changes = []      # (second, how many new border satellites)
        self.ever = set(start.border_sats)  # everybody who has been one during this run
        self.dead_since = {}

    def new_borders(self, begin=0, end=float("inf")):
        return sum(n for second, n in self.changes if begin <= second < end)

    def step(self, net, second):
        """Called by the network every second, after the failures of that second are known."""
        gone, broken = self._gone(net, second) if self.replace_after else (set(), set())
        planned = self.update_every and second % self.update_every == 0
        if not gone and not planned:
            return
        net.move_satellites(second)
        old = self.current
        borders = self.segmenter.pick_borders(net, old.member, keep=old.borders, drop=gone, avoid=broken)
        if borders == old.borders and not old.retiring:
            return
        active = {s for sats in borders.values() for s in sats}
        retiring = {s: set(old.serves[s]) for s in old.border_sats - active - gone}
        self.current = Segments(old.member, borders, retiring)
        self.version += 1
        appointed = active - old.border_sats
        self.ever |= appointed
        if appointed:
            self.changes.append((second, len(appointed)))

    def _gone(self, net, second):
        """Border satellites that have been cut off for long enough, and all satellites that are cut off right now."""
        connected = {s for l in net.sat_links() if l not in net.down for s in l}
        self.dead_since = {s: self.dead_since.get(s, second) for s in self.current.border_sats - connected}
        gone = {s for s, since in self.dead_since.items() if second - since >= self.replace_after}
        return gone, set(range(net.n_sats)) - connected


class KMedoids(Segmenter):
    """k groups around k centre satellites, so that everybody is close to its centre (Yanev et al.)."""

    def __init__(self, k=3, borders_per_pair=1, tries=10, seed=0):
        super().__init__(borders_per_pair)
        self.k, self.tries, self.seed = k, tries, seed

    def distance(self, net, latency):
        """What "close" means. Movement-based segments could return e.g. the average latency over the next orbit."""
        return latency

    def assign(self, net, latency):
        if self.k > net.n_sats:
            raise ValueError(f"k-medoids: {self.k} segments, but there are only {net.n_sats} satellites")
        d = self.distance(net, latency)
        rng = np.random.default_rng(self.seed)
        best_cost, best = np.inf, None
        for _ in range(self.tries):
            centres = rng.choice(net.n_sats, self.k, replace=False)
            for _ in range(100):
                group = d[:, centres].argmin(axis=1)
                members = [np.flatnonzero(group == i) for i in range(self.k)]
                # A group is empty if its centre is in the same place as another centre. It then keeps its centre.
                new = np.array([m[d[np.ix_(m, m)].sum(axis=1).argmin()] if len(m) else centre
                                for m, centre in zip(members, centres)])
                if (new == centres).all():
                    break
                centres = new
            cost = d[:, centres].min(axis=1).sum()
            if cost < best_cost:
                best_cost, best = cost, d[:, centres].argmin(axis=1)
        return best


class Stripes(Segmenter):
    """Neighbouring orbits together (RFC 9717). A satellite never leaves its orbit, so it never changes stripe.

    The RFC expects links between neighbouring orbits. NearestSideLinks may link orbits that cross instead, so also
    try the fixed grid (--sides grid).
    """

    def __init__(self, k=4, borders_per_pair=1):
        super().__init__(borders_per_pair)
        self.k = k

    def assign(self, net, latency):
        if self.k > net.orbits:
            raise ValueError(f"stripes: {self.k} segments, but there are only {net.orbits} orbits")
        return net.orbit_of * self.k // net.orbits
