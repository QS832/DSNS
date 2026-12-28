"""The four routing schemes of Yanev et al. They differ in what a satellite knows about failures.

The simulator (simulate.py) calls:
  start(net, packet)        the sending ground station plans the route
  step(net, node, packet)   the packet is at `node`: GO to packet.route[0], WAIT, or an Ask
  answer(net, node, packet) the reply to an Ask has arrived

packet.route holds the nodes still to visit.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from heapq import heappop, heappush

from .network import link

GO, WAIT = "go", "wait"
QUESTION, ANSWER = 100, 1000  # bytes, for asking a border satellite (our assumption)


@dataclass
class Ask:
    """The satellite asks a border satellite for its failure information. No answer comes if the border is down."""
    border: int
    delay: float      # until the reply, or until the satellite gives up on this border
    answered: bool


class Router(ABC):
    name = "?"

    def __init__(self, paths):
        self.paths = paths

    def start(self, net, packet):
        """Default: plan the whole route on the predicted topology, unaware of failures (except its own uplinks)."""
        own = self.own_failures(net, packet.source)
        packet.route = self.paths.path(net, packet.source, packet.destination, avoid=own) or []

    @abstractmethod
    def step(self, net, node, packet):
        pass

    @staticmethod
    def own_failures(net, node):
        """Every node notices when one of its own links is down."""
        return {link(node, n) for n in net.graph[node]} & net.down

    @staticmethod
    def first_problem(net, node, route, known):
        """Index of the first hop that we know will not work, or None."""
        for i, (a, b) in enumerate(zip([node, *route], route)):
            if b not in net.graph[a] or link(a, b) in known:
                return i
        return None

    def next_hop_works(self, net, node, packet):
        return bool(packet.route) and net.is_up(node, packet.route[0])


class SourceRouting(Router):
    """The ground station fixes the route. If a link is down, the message waits there."""
    name = "source"

    def step(self, net, node, packet):
        return GO if self.next_hop_works(net, node, packet) else WAIT


class NeighbourRouting(Router):
    """Satellites know the failures up to two hops away, and make a small detour to the far side of the broken link."""
    name = "neighbour"

    def __init__(self, paths, detour_hops=3):
        super().__init__(paths)
        self.detour_hops = detour_hops  # the detour stays within this many hops (not given in the paper)

    def known(self, net, node):
        """My own failures, plus those my working neighbours tell me about."""
        known = self.own_failures(net, node)
        for n in net.graph[node]:
            if net.is_up(node, n) and not net.is_station(n):
                known |= self.own_failures(net, n)
        return known

    def nearby(self, net, node):
        area, edge = {node}, {node}
        for _ in range(self.detour_hops):
            edge = {n for e in edge if not net.is_station(e) for n in net.graph[e]} - area
            area |= edge
        return area

    def step(self, net, node, packet):
        known = self.known(net, node)
        area = None
        for _ in range(len(packet.route) + 1):
            problem = self.first_problem(net, node, packet.route, known)
            if problem is None:
                break
            area = area or self.nearby(net, node)
            far_side = packet.route[problem]
            detour = self.paths.path(net, node, far_side, avoid=known, allowed=area)
            if detour is None:
                break
            packet.route = detour + packet.route[problem + 1:]
            packet.reroutes += 1
        return GO if self.next_hop_works(net, node, packet) else WAIT


class GlobalRouting(Router):
    """Everybody knows every failure at once. Impossible in practice: this is the best case."""
    name = "global"

    def start(self, net, packet):
        packet.route = self.paths.path(net, packet.source, packet.destination, avoid=net.down) or []

    def step(self, net, node, packet):
        if not packet.route or self.first_problem(net, node, packet.route, net.down) is not None:
            route = self.paths.path(net, node, packet.destination, avoid=net.down)
            if route is None:
                return WAIT
            packet.route = route
            packet.reroutes += 1
        return GO


class SegmentRouting(Router):
    """Border satellites know the failures of the segments they connect. Others ask them when they need a new route.

    A planned message travels in legs: to a border satellite, to the next one, ..., to the destination.
    packet.route is then the current leg only. Each border satellite plans the next leg with what it knows.

    direct=False  legs from the very start (our reading of the paper). Border satellites reroute without asking,
                  so requests are rare.
    direct=True   start on the plain shortest path, and only go via border satellites after a problem.
                  Shorter when nothing is broken, and it shows what asking for a route costs.

    If all border satellites of a segment are down, nobody collects its failures: satellites and ground stations
    there only know their own broken links.
    no_answer     what a satellite does at a broken link when no border satellite answers:
                  "wait" for the link to come back, or "detour" along the shortest path around its own broken links.
    """

    def __init__(self, paths, segment_map, direct=False, timeout=0.2, no_answer="wait"):
        super().__init__(paths)
        self.map, self.direct = segment_map, direct
        self.name = "segment-direct" if direct else "segment"
        self.timeout = timeout  # how long to wait for a border satellite that does not answer (our assumption)
        self.no_answer = no_answer
        self._cache, self._cache_version = {}, None

    @property
    def segments(self):
        """The segments and border satellites of this moment."""
        return self.map.current

    # ---- who knows what
    def border_works(self, net, border):
        return any(net.is_up(border, n) for n in net.graph[border])

    def informed(self, net, homes):
        """The segments that still have a working border satellite to collect and share their failures."""
        return {s for s in homes if any(self.border_works(net, b) for b in self.segments.guards[s])}

    def knowledge(self, net, homes):
        """All failures that touch these segments."""
        member = self.segments.member
        return {l for l in net.down if any(n < net.n_sats and member[n] in homes for n in l)}

    def homes(self, node):
        """The segments a satellite can route in: its own, or both for a border satellite."""
        return self.segments.serves.get(node) or {self.segments.member[node]}

    def station_homes(self, net, station, closest_only):
        sats = sorted(net.graph[station], key=net.graph[station].get)
        return {self.segments.member[s] for s in (sats[:1] if closest_only else sats)}

    # ---- planning
    def area(self, net, segment):
        """Where a leg may go: the segment, its border satellites, and ground stations as end points."""
        return self.segments.inside[segment] | set(self.segments.guards[segment]) | set(net.stations)

    def planned(self, net, border, segment):
        """Predicted cost from a border satellite to everything in a segment. Kept until links or border satellites change."""
        version = net.version, self.map.version
        if self._cache_version != version:
            self._cache, self._cache_version = {}, version
        if (border, segment) not in self._cache:
            self._cache[border, segment] = self.paths.distances(net, border, allowed=self.area(net, segment))
        return self._cache[border, segment]

    def plan(self, net, node, destination, homes, known, visited=()):
        """The first leg of the cheapest chain node -> border -> ... -> destination, or None.

        In the segments we know about (homes) we avoid the known failures. Further on we use the prediction.
        Border satellites the message already visited are skipped. Otherwise two of them that know different
        failures can keep sending it back to each other.
        """
        goals = self.station_homes(net, destination, closest_only=False)
        queue, done = [], set()

        def add(cost, distances, segment, first):
            for border in self.segments.guards[segment]:
                if border in distances and border not in done and border != node and border not in visited:
                    heappush(queue, (cost + distances[border], border, first or (segment, border)))
            if segment in goals and destination in distances:
                heappush(queue, (cost + distances[destination], destination, first or (segment, destination)))

        for segment in sorted(homes):
            add(0.0, self.paths.distances(net, node, avoid=known, allowed=self.area(net, segment)), segment, None)
        while queue:
            cost, place, first = heappop(queue)
            if place == destination:
                segment, target = first
                return self.paths.path(net, node, target, avoid=known, allowed=self.area(net, segment))
            if place not in done:
                done.add(place)
                for segment in sorted(self.segments.serves[place]):
                    if segment in homes:
                        ahead = self.paths.distances(net, place, avoid=known, allowed=self.area(net, segment))
                    else:
                        ahead = self.planned(net, place, segment)
                    add(cost, ahead, segment, first)
        return None

    def start(self, net, packet):
        homes = self.station_homes(net, packet.source, closest_only=True)
        known = self.knowledge(net, self.informed(net, homes)) | self.own_failures(net, packet.source)
        if self.direct:
            route = self.paths.path(net, packet.source, packet.destination, avoid=known)
        else:
            route = self.plan(net, packet.source, packet.destination, homes, known)
        if route is None:  # no chain of border satellites works: send it along the plain shortest path
            super().start(net, packet)
            packet.fallback = True
        else:
            packet.route = route

    # ---- forwarding
    def step(self, net, node, packet):
        if net.is_station(node):
            if not self.next_hop_works(net, node, packet):
                self.start(net, packet)  # its uplink is gone: plan again over another satellite
            return GO if self.next_hop_works(net, node, packet) else WAIT
        is_border = node in self.segments.serves
        homes = self.homes(node) if is_border else self.informed(net, self.homes(node))
        # As in the paper, noticing a problem further along the leg is free. Getting the details to reroute is not.
        known = set() if packet.stuck else self.knowledge(net, homes)
        known |= self.own_failures(net, node)
        if packet.route and self.first_problem(net, node, packet.route, known) is None:
            return GO
        if is_border:  # it has the information itself. Use all of it, also if an earlier try got the message stuck
            return self._reroute(net, node, packet, self.knowledge(net, homes) | known)
        return self._ask(net, node, packet)

    def _ask(self, net, node, packet):
        planned = self.paths.distances(net, node)
        options = [b for b in self.segments.guards[self.segments.member[node]] if b not in packet.asked and b in planned]
        if not options:  # nobody left to ask
            packet.asked.clear()
            packet.stuck = True
            return self._nobody_answers(net, node, packet)
        border = min(options, key=planned.get)
        packet.asked.add(border)
        # The question and the answer take the fastest working path there and back. This is a calculated time:
        # they are not real messages yet, so they never get lost and never wait in a queue.
        route = self.paths.path(net, node, border, avoid=net.down)
        delay = float("inf")
        if route is not None:
            delay = sum(net.link_layer.travel_time(net, node, route, size) for size in (QUESTION, ANSWER))
        if delay > self.timeout:
            return Ask(border, self.timeout, answered=False)
        return Ask(border, delay, answered=True)

    def _nobody_answers(self, net, node, packet):
        if self.next_hop_works(net, node, packet):
            return GO
        if self.no_answer == "detour":
            route = self.paths.path(net, node, packet.destination, avoid=self.own_failures(net, node))
            if route is not None:
                packet.route = route
                packet.reroutes += 1
                return GO
        return WAIT

    def answer(self, net, node, packet):
        packet.asked.clear()
        known = self.knowledge(net, self.homes(node)) | self.own_failures(net, node)
        return self._reroute(net, node, packet, known)

    def _reroute(self, net, node, packet, known):
        arrived = not packet.route  # at the end of a leg, planning the next one is normal, not a reroute
        route = self.plan(net, node, packet.destination, self.homes(node), known, packet.visited)
        if route is None:
            packet.stuck = True  # nothing better: carry on to the broken link and wait there
            return GO if self.next_hop_works(net, node, packet) else WAIT
        packet.stuck = False
        packet.route = route
        packet.reroutes += not arrived
        return GO
