"""Runs messages through DSNS and measures them.

Every trip is a "ping" from one ground station to another, answered by a "pong". The round-trip time (RTT) is
the time between sending the ping and receiving the pong. The pong plans its own route, so it can differ.
"""
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
from scipy.stats import t as student_t

from dsns.events import Event
from dsns.message import (DropReason, HybridDirectMessage, MessageCreatedEvent, MessageDeliveredEvent,
                          MessageDroppedEvent, MessageLostEvent, hashable)
from dsns.message_actors import MessageRoutingActor
from dsns.simulation import Actor, Simulation

from .links import IdealLinks
from .routing import GO, WAIT, Ask


@hashable
@dataclass(kw_only=True)
class Packet(HybridDirectMessage):  # "hybrid" = LTP can send part of it unreliably. We send everything reliably.
    trip: "Trip"
    route: list = field(default_factory=list)    # nodes still to visit
    visited: Counter = field(default_factory=Counter)
    asked: set = field(default_factory=set)      # border satellites asked since the last answer
    stuck: bool = False                          # rerouting failed, so don't keep asking on the way
    fallback: bool = False                       # no chain of border satellites existed at the start
    reroutes: int = 0

    def copy(self, keep_uid=True):
        """LTP gives the next satellite a copy. It needs its own lists, or both copies would change the same route."""
        new = super().copy(keep_uid)
        new.route, new.visited, new.asked = list(self.route), Counter(self.visited), set(self.asked)
        return new


def make_packet(source, destination, data, trip):
    return Packet(source=source, destination=destination, data=data, trip=trip,
                  size=trip.size, reliable_data_size=trip.size, unreliable_data_size=0)


@dataclass(eq=False)
class Trip:
    """Everything we measure about one ping and its pong."""
    source: int
    destination: int
    sent: float
    size: int                                    # bytes, of the ping and of the pong
    ideal: float                                 # RTT of the shortest path if nothing were broken
    rtt: float = None                            # None = lost
    lost: str = ""                               # why
    hops: int = 0
    loops: int = 0                               # times a satellite saw the same message again
    reroutes: int = 0
    fallback: bool = False
    resent: int = 0                              # segments lost on a link, which LTP had to repair
    handed_back: int = 0                         # times a link disappeared while LTP was still busy
    delivered: set = field(default_factory=set)  # "ping" and "pong" once they have arrived
    stored: float = 0.0                          # time spent waiting for a link to come back
    requests: list = field(default_factory=list)  # (time, satellite, border, seconds, answered) per route request
    log: list = field(default_factory=list)       # (time, node, "ping" or "pong") for every node on the way


class RouteReplyEvent(Event):
    """A border satellite's answer reaches the satellite that asked (or the satellite gives up waiting)."""

    def __init__(self, time, node, packet, ask):
        super().__init__(time, ["node", "ask"])
        self.node, self.packet, self.ask = node, packet, ask


class RetryEvent(Event):
    """A stored message looks again whether it can continue."""

    def __init__(self, time, node, packet):
        super().__init__(time, ["node"])
        self.node, self.packet = node, packet


class StartTripEvent(Event):
    """A ground station wants to send a ping."""

    def __init__(self, time, source, destination):
        super().__init__(time, ["source", "destination"])
        self.source, self.destination = source, destination


class ForwardingActor(MessageRoutingActor):
    """Moves packets hop by hop. All decisions about where to go are made by the router.

    MessageRoutingActor carries a message over a link and calls the handle_message_... methods. We replace what
    happens when a message is created or arrives, because our routers plan whole routes, wait and ask questions.
    How a message gets over one link is up to the link layer.
    """

    def __init__(self, router, link_layer, give_up=60.0, retry=1.0, max_loops=20):
        # routing is only used by the methods we replace: our router decides instead
        super().__init__(routing=None, **link_layer.routing_options)
        self.router, self.link_layer = router, link_layer
        self.give_up = give_up      # drop a message this long after it was sent (not given in the paper)
        self.retry = retry          # how often a stored message looks again
        self.max_loops = max_loops  # drop a message after this many repeat visits (not given in the paper)

    def handle_message_created_event(self, net, event, packet):
        self.router.start(net, packet)
        packet.visited[packet.source] += 1
        packet.trip.log.append((event.time, packet.source, packet.data))
        return self.move(net, event.time, packet.source, packet)

    def handle_message_received_event(self, net, event, packet):
        return self.arrive(net, event.time, event.destination, packet)

    def handle_message_reroute_event(self, net, event, packet):
        """The link disappeared before LTP was done. The packet is still here, so decide again.
        (The other side may have it already. Then two copies travel on, and the first to arrive counts.)"""
        packet = packet.copy()  # segments still in flight belong to the old one, whose route must not change any more
        packet.trip.handed_back += 1
        packet.route.insert(0, event.previous_destination)  # the hop that did not happen
        return self.move(net, event.time, event.source, packet)

    def handle_event(self, net, event):
        if isinstance(event, MessageLostEvent):
            event.message.underlying_message.trip.resent += 1
            return []
        if isinstance(event, MessageDroppedEvent) and event.reason == DropReason.RETRANSMISSION_RETRIES_EXHAUSTED:
            event.message.trip.lost = "link errors"
            return self.finish(event.message)
        if isinstance(event, RetryEvent):
            packet = event.packet
            if not packet.route and event.node == packet.source:
                self.router.start(net, packet)  # the ground station had no route at all: plan again
            return self.move(net, event.time, event.node, packet)
        if isinstance(event, RouteReplyEvent):
            action = (self.router.answer if event.ask.answered else self.router.step)(net, event.node, event.packet)
            return self.act(net, event.time, event.node, event.packet, action)
        return super().handle_event(net, event)

    def arrive(self, net, now, node, packet):
        packet.trip.hops += 1
        packet.trip.log.append((now, node, packet.data))
        if node == packet.destination:
            if packet.data in packet.trip.delivered:
                return [MessageDroppedEvent(now, node, packet, DropReason.DUPLICATE)]
            packet.trip.delivered.add(packet.data)
            events = [MessageDeliveredEvent(now, node, packet)]
            if packet.data == "ping":
                events.append(MessageCreatedEvent(now, make_packet(node, packet.source, "pong", packet.trip)))
            else:
                packet.trip.rtt, packet.trip.lost = now - packet.trip.sent, ""
            return events + self.finish(packet)
        if packet.visited[node]:
            packet.trip.loops += 1
        packet.visited[node] += 1
        if sum(packet.visited.values()) - len(packet.visited) > self.max_loops:
            return self.drop(now, node, packet, "loop")
        return self.move(net, now, node, packet)

    def move(self, net, now, node, packet):
        if packet.data in packet.trip.delivered:
            return []  # another copy got there first: stop this one, or it would still add to the trip's numbers
        return self.act(net, now, node, packet, self.router.step(net, node, packet))

    def act(self, net, now, node, packet, action):
        if isinstance(action, Ask):
            packet.trip.requests.append((now, node, action.border, action.delay, action.answered))
            return [RouteReplyEvent(now + action.delay, node, packet, action)]
        if action == WAIT:
            if now + self.retry - packet.time > self.give_up:
                return self.drop(now, node, packet, "too late")
            packet.trip.stored += self.retry
            return [RetryEvent(now + self.retry, node, packet)]
        assert action == GO and net.is_up(node, packet.route[0]), "the router chose a link that does not work"
        return self.link_layer.send(now, node, packet.route.pop(0), packet)

    def drop(self, now, node, packet, reason):
        packet.trip.lost = reason
        return [MessageDroppedEvent(now, node, packet, DropReason.INDICATED)] + self.finish(packet)

    def finish(self, packet):
        packet.trip.reroutes += packet.reroutes
        packet.trip.fallback |= packet.fallback
        return []


def make_traffic(net, seconds, per_second, seed=0):
    """(time, source, destination) between random ground stations, at random moments."""
    pings = round(seconds * per_second)
    if pings < 1:
        raise ValueError(f"no traffic: {seconds} s at {per_second} pings per second is less than one ping")
    rng = np.random.default_rng(seed)
    times = np.sort(rng.uniform(0, seconds, pings))
    return [(float(t), *map(int, rng.choice(list(net.stations), 2, replace=False))) for t in times]


class TripStarter(Actor):
    """Turns the traffic list into pings, and notes the best possible RTT at that moment."""

    def __init__(self, traffic, paths, size):
        super().__init__()
        self.traffic, self.paths, self.size, self.trips = traffic, paths, size, []

    def initialize(self):
        return [StartTripEvent(*trip) for trip in self.traffic]

    def handle_event(self, net, event):
        if not isinstance(event, StartTripEvent):
            return []
        source, destination = event.source, event.destination
        route = self.paths.path(net, source, destination)
        ideal = 2 * net.link_layer.travel_time(net, source, route, self.size) if route else float("nan")
        trip = Trip(source, destination, event.time, self.size, ideal)
        self.trips.append(trip)
        return [MessageCreatedEvent(event.time, make_packet(source, destination, "ping", trip))]


def run(net, router, traffic, best_paths, link_layer=None, size=1000, give_up=60.0):
    """Send all traffic, wait until every message arrived or was dropped, and return the trips."""
    net.link_layer = link_layer or IdealLinks()
    net.hop_time = net.link_layer.sending_time(size)
    starter = TripStarter(traffic, best_paths, size)
    # The clock moves in steps of 1 s: positions and failures are at most 1 s off, message times stay exact.
    actors = [starter, *net.link_layer.actors(), ForwardingActor(router, net.link_layer, give_up)]
    sim = Simulation(net, actors=actors, timestep=1.0)
    sim.initialize()
    end = traffic[-1][0] + 3 * give_up
    while not sim.event_queue.empty() and sim.time < end:
        sim.step()
        if len(starter.trips) == len(traffic) and all(t.rtt or t.lost for t in starter.trips[-50:]) \
                and all(t.rtt or t.lost for t in starter.trips):
            break  # everything has arrived or is lost
    return starter.trips


# ---------------------------------------------------------------- summary
# All percentages are of the trips that were sent, except ask share.
# lost %       trips whose ping or pong never arrived. The next four add up to it:
#   late %       waited too long for a link             loop %        came back to the same satellites too often
#   link err %   LTP gave up on a link                  unfinished %  still on its way when the simulation ended
# fallback %   segment routing found no chain of border satellites at the start, and used the plain shortest path
# in 500 ms %  trips whose pong was back within 500 ms. Lost = never, so losing the difficult trips does not help.
#              The limits are our assumption: see --within
# RTT ms       median round-trip time of the trips that came back. Not comparable between rows that lose different trips
# RTT common   the same, over the trips that came back in EVERY row of the table: use this one to compare rows
# RTT p97      97% of the trips that came back are faster than this
# x ideal      median of RTT / best possible RTT with nothing broken, no lost segments and empty queues
# stored %     trips that had to wait for a link to come back at least once
# resent       segments per trip that got lost on a link and were sent again (LTP only)
# reroutes     new routes per trip              asks         questions to border satellites per trip
# ask ms       median time to get an answer     ask share %  part of the RTT spent waiting for answers (average)
# new borders  how many satellites became a border satellite, for schemes that have them
REASONS = {"late %": "too late", "loop %": "loop", "link err %": "link errors", "unfinished %": ""}
WITHIN = (200, 500, 2000)  # ms
NAN = float("nan")


def in_time(limit):
    """The name of the column for this limit in ms."""
    return f"in {limit} ms %"


def columns(within):
    return ["lost %", *REASONS, "fallback %", *map(in_time, within), "RTT ms", "RTT common", "RTT p97", "x ideal", "hops",
            "loops", "stored %", "resent", "reroutes", "asks", "ask ms", "ask share %", "new borders"]


@dataclass
class Table:
    """The results of one seed. All rows must be about the same traffic, or RTT common means nothing."""
    title: str
    rows: list = field(default_factory=list)  # (label, trips, new borders or None)
    pairs: list = field(default_factory=list)  # (label, reference label), for the table of differences

    def add(self, label, trips, new_borders=None):
        self.rows.append((label, trips, new_borders))

    def compare(self, label, reference):
        """Also show row `label` minus row `reference`."""
        self.pairs.append((label, reference))

    def summaries(self, within=WITHIN):
        """({label: numbers}, how many trips came back in every row, how many trips were sent)."""
        common = set.intersection(*({trip_id(t) for t in trips if t.rtt is not None} for _, trips, _ in self.rows))
        return {label: summary(trips, common, borders, within) for label, trips, borders in self.rows}, len(common), len(self.rows[0][1])


def trip_id(trip):
    return trip.sent, trip.source, trip.destination


def summary(trips, common=(), new_borders=None, within=WITHIN):
    """One row of numbers. NaN = nothing to measure."""
    row = dict.fromkeys(columns(within), NAN)
    if new_borders is not None:
        row["new borders"] = new_borders
    if not trips:
        return row
    back = [t for t in trips if t.rtt is not None]
    rtt = np.array([t.rtt for t in back]) * 1e3
    asks = [r[3] for t in trips for r in t.requests]
    row["lost %"] = 100 * (1 - len(back) / len(trips))
    for column, reason in REASONS.items():
        row[column] = 100 * np.mean([t.rtt is None and t.lost == reason for t in trips])
    row["fallback %"] = 100 * np.mean([t.fallback for t in trips])
    for limit in within:
        row[in_time(limit)] = 100 * np.sum(rtt <= limit) / len(trips)  # of all trips sent, not only those that came back
    if back:
        row["RTT ms"], row["RTT p97"] = np.median(rtt), np.percentile(rtt, 97)
        row["x ideal"] = np.median([t.rtt / t.ideal for t in back])
        row["hops"] = np.mean([t.hops for t in back])
        row["ask share %"] = 100 * np.mean([sum(r[3] for r in t.requests) / t.rtt for t in back])
    if common:
        row["RTT common"] = np.median([t.rtt for t in back if trip_id(t) in common]) * 1e3
    row["stored %"] = 100 * np.mean([t.stored > 0 for t in trips])
    row["resent"] = np.mean([t.resent for t in trips])
    row["loops"] = np.mean([t.loops for t in trips])
    row["reroutes"] = np.mean([t.reroutes for t in trips])
    row["asks"] = len(asks) / len(trips)
    row["ask ms"] = np.median(asks) * 1e3 if asks else NAN
    return row


def mean_ci(values):
    """Mean over the seeds, and half the width of its 95% confidence interval (Student's t). Seeds without a value
    are left out."""
    values = np.array([v for v in values if v == v], dtype=float)
    if len(values) == 0:
        return NAN, NAN
    if len(values) == 1:
        return values[0], NAN
    return values.mean(), student_t.ppf(0.975, len(values) - 1) * values.std(ddof=1) / np.sqrt(len(values))


def cell(values):
    """Mean ± interval as text, for one value per seed."""
    mean, half = mean_ci(values)
    if mean != mean:
        return "-"
    return f"{mean:.1f}" + (f"±{half:.1f}" if half == half else "±?" if len(values) > 1 else "")


def print_table(title, per_seed):
    """per_seed: Table.summaries() of the same table, once for every seed."""
    first = per_seed[0][0]
    names = list(next(iter(first.values())))
    lines = [["", *names]]
    for label in first:
        lines.append([label, *(cell([rows[label][c] for rows, _, _ in per_seed]) for c in names)])
    common, sent = (" + ".join(str(s[i]) for s in per_seed) for i in (1, 2))
    print(f"\n  {title}   (RTT common: {common} of {sent} trips)")
    print_lines(lines)


MIN_SEEDS = 5  # fewer replicates are not enough for a claim


def difference(per_seed, label, reference, column):
    """Row minus reference, once for every seed. Both had the same traffic, links and failures, so what makes one
    seed harder than another mostly drops out. The interval is therefore about the difference itself."""
    return [rows[label][column] - rows[reference][column] for rows, _, _ in per_seed]


def difference_cell(values):
    """* = the 95% interval does not contain 0, with enough seeds. (n) = only n seeds had a value."""
    mean, half = mean_ci(values)
    n = sum(v == v for v in values)
    clear = n >= MIN_SEEDS and abs(mean) > half
    return cell(values) + ("*" if clear else "") + (f" ({n})" if 0 < n < len(values) else "")


def print_differences(title, pairs, per_seed, within=WITHIN):
    """pairs: Table.pairs. per_seed: as for print_table. Of the limits in within, only the middle one is compared."""
    if not pairs:
        return
    compared = ["lost %", in_time(within[len(within) // 2]), "RTT common"]
    lines = [["", *compared]]
    for label, reference in pairs:
        cells = (difference_cell(difference(per_seed, label, reference, c)) for c in compared)
        lines.append([f"{label}  minus  {reference}", *cells])
    print(f"\n  Differences: {title}")
    print_lines(lines)


def print_lines(lines):
    """Lines of text cells, in columns. The first cell is the label."""
    widths = [max(map(len, column)) for column in zip(*lines)]
    for label, *cells in lines:
        print(f"  {label:{widths[0]}}" + "".join(f"{c:>{w + 2}}" for c, w in zip(cells, widths[1:])), flush=True)
