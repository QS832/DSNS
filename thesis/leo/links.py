"""The link layer: what it takes to get a message over ONE link. Routing (routing.py) sits on top and never sees this.

  IdealLinks   distance / speed of light, nothing else
  LtpLinks     DSNS's own Licklider Transmission Protocol (RFC 5326), as used for space links

With LTP, one hop goes like this:
  1. the message is cut into segments, which wait in the link's queue and are sent at the link's speed
  2. a segment can get lost. The last one is a "checkpoint": it asks the other side what arrived
  3. the other side passes the complete message on straight away, and answers with a report
  4. missing segments are sent again. If no report comes back in time, the checkpoint is sent again
If the link disappears before the report is in, DSNS hands the message back to the routing, which picks another way.

LTP makes each hop reliable, not the whole trip: a satellite that goes down can still take messages with it.
"""
from dsns.events import Event, LinkDownEvent, LinkUpEvent
from dsns.message import LossConfig, LTPConfig, LTPSegmentCreatedEvent, MessageSentEvent
from dsns.simulation import Actor
from dsns.transmission import (LinkTransmissionActor, LTPMessageRetransmissionActor, MessageLocationTracker,
                               RetransmissionConfig)

from .paths import latency


class IdealLinks:
    name = "ideal"
    routing_options = {}

    def actors(self):
        return []

    def send(self, time, node, next_node, packet):
        return [MessageSentEvent(time, node, next_node, packet)]

    def sending_time(self, size):
        """Seconds to put this many bytes on a link."""
        return 0.0

    def travel_time(self, net, start, route, size):
        """Time for a message along a route if nothing gets lost and no queue is in the way."""
        return latency(net, start, route) + len(route) * self.sending_time(size)


class LtpLinks(IdealLinks):
    """Keeps the state of every LTP session, so make a new one for every simulation.

    mbit     link speed in Mbit/s          loss      chance that a segment gets lost, on every link
    segment  largest segment in bytes      margin    the sender waits for the report: round trip + 2 x margin.
    retries  after this many, give up                RFC 5325 suggests 2 s, for deep space. In LEO that is very long.
    """
    name = "ltp"

    def __init__(self, mbit=100.0, loss=0.0, segment=8192, margin=0.01, retries=10, seed=0):
        self.bytes_per_second = mbit * 1e6 / 8
        self.config = LTPConfig(max_segment_size=segment)
        self.timers = RetransmissionConfig(timeout=lambda round_trip: round_trip + 2 * margin, max_retries=retries)
        # Goes to DSNS's MessageRoutingActor, which decides whether a segment gets lost
        self.routing_options = dict(model_bandwidth=True, reliable_transfer_config=self.config,
                                    loss_config=LossConfig(seed=seed, default_loss_probability=loss))

    def actors(self):
        tracker = MessageLocationTracker()  # which message is on which link, shared by the two actors
        return [LinkWatcher(),
                LinkTransmissionActor(self.bytes_per_second, buffer_if_link_busy=True, message_location_tracker=tracker),
                LTPMessageRetransmissionActor(self.timers, model_bandwidth=True, message_location_tracker=tracker)]

    def send(self, time, node, next_node, packet):
        segments = self.config.get_messages(time, node, next_node, packet)
        return [LTPSegmentCreatedEvent(time, s) for s in segments]

    def sending_time(self, size):
        return size / self.bytes_per_second


class TickEvent(Event):
    def __init__(self, time):
        super().__init__(time, [])


class LinkWatcher(Actor):
    """Tells DSNS's link actors which links came and went. DSNS only does this itself with its lookahead routing."""
    JUST_AFTER = 1e-6  # the clock moves to second s+1 at the first event after s, so be that event

    def __init__(self):
        super().__init__()
        self.links = None

    def initialize(self):
        return [TickEvent(self.JUST_AFTER)]

    def handle_event(self, net, event):
        if not isinstance(event, TickEvent):
            return []
        now = set(net.links)
        before, self.links = (now if self.links is None else self.links), now
        return ([LinkDownEvent(event.time, a, b) for a, b in sorted(before - now)]
                + [LinkUpEvent(event.time, a, b) for a, b in sorted(now - before)]
                + [TickEvent(event.time + 1.0)])
