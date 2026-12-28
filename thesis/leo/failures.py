"""What breaks, and when. A failure model has one method: step(net, second) returns the links that are down."""
from .network import link

import numpy as np


class RandomLinks:
    """A fixed share of the satellite links is down at any time, each for `seconds`.

    immune: satellites whose links never fail like this. The paper protects the border satellites.
    """

    def __init__(self, share, seconds=60, immune=(), seed=0):
        self.share, self.seconds, self.immune = share, seconds, set(immune)
        self.rng = np.random.default_rng(seed)
        self.started = False
        self.until = {}  # until[link] = second at which it works again

    def step(self, net, second):
        exists = net.sat_links()
        current = set(exists)
        self.until = {l: end for l, end in self.until.items() if end > second and l in current}
        missing = round(self.share * len(exists)) - len(self.until)
        if missing > 0:
            options = [l for l in exists if l not in self.until and not self.immune & set(l)]
            for i in self.rng.choice(len(options), min(missing, len(options)), replace=False):
                # At the start, spread the repair times so that they don't all come back together
                duration = self.rng.integers(1, self.seconds + 1) if not self.started else self.seconds
                self.until[options[i]] = second + int(duration)
        self.started = True
        return set(self.until)


class SatellitesDown:
    """Targeted attack: these satellites lose every link, ground links included, for a while.

    targets: a set, or a function that gives the set when the attack begins (for border satellites that change).
    """

    def __init__(self, targets, start=450, seconds=300):
        self.targets, self.start, self.end = targets, start, start + seconds

    def step(self, net, second):
        if not self.start <= second < self.end:
            return set()
        if callable(self.targets):
            self.targets = self.targets()
        self.targets = set(self.targets)
        satellite_links = {l for l in net.sat_links() if self.targets & set(l)}
        # Ground links change all the time, so block every one these satellites could have
        return satellite_links | {link(sat, station) for sat in self.targets for station in net.stations}


class Together:
    """Several failure models at once."""

    def __init__(self, *models):
        self.models = models

    def step(self, net, second):
        return set().union(*(m.step(net, second) for m in self.models))
