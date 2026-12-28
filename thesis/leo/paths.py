"""Finding a path. The routing schemes only call path() and distances(), so the algorithm can be swapped here.

  PathFinder("latency")  Dijkstra on link delay + the time to put the message on the link (net.hop_time)
  PathFinder("hops")     Dijkstra on hop count, which is what OSPF does when every link has the same cost
"""
from heapq import heappop, heappush


class PathFinder:
    def __init__(self, cost="latency"):
        if cost not in ("latency", "hops"):
            raise ValueError(f"unknown cost {cost!r}")
        self.cost = cost

    def _search(self, net, start, avoid, allowed, goal=None):
        """Dijkstra. avoid: links not to use. allowed: nodes we may pass through (None = all)."""
        hops, hop_time = self.cost == "hops", net.hop_time
        distance, previous, done = {start: 0.0}, {}, set()
        queue = [(0.0, start)]
        while queue:
            d, node = heappop(queue)
            if node in done:
                continue
            done.add(node)
            if node == goal:
                break
            if node >= net.n_sats and node != start:
                continue  # ground stations end a path, they never pass messages on
            for other, delay in net.graph[node].items():
                if other in done or (allowed is not None and other not in allowed):
                    continue
                if avoid and ((node, other) if node < other else (other, node)) in avoid:
                    continue
                new = d + (1.0 if hops else delay + hop_time)
                if new < distance.get(other, float("inf")):
                    distance[other], previous[other] = new, node
                    heappush(queue, (new, other))
        return distance, previous

    def path(self, net, start, goal, avoid=(), allowed=None):
        """The nodes after start, up to and including goal. None if there is no path."""
        if start == goal:
            return []
        _, previous = self._search(net, start, avoid, allowed, goal)
        if goal not in previous:
            return None
        route = [goal]
        while previous[route[-1]] != start:
            route.append(previous[route[-1]])
        return route[::-1]

    def distances(self, net, start, avoid=(), allowed=None):
        """The cost from start to every node it can reach."""
        return self._search(net, start, avoid, allowed)[0]


def latency(net, start, route):
    """Travel time along a route, in seconds."""
    return sum(net.graph[a][b] for a, b in zip([start, *route], route))
