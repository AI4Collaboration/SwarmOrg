"""Within-swarm forecasts for two independent panels of domain-local technical codes."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import mean
from string import ascii_uppercase

from swarmorg.technical import OUTSIDE, UNKNOWN


@dataclass(frozen=True)
class Work:
    team: str
    uid: int
    actor: str
    start: int
    end: int
    turn: int
    last_turn: int
    # One code per rater on the selected axis. Concatenate both axes for joint focus.
    codes: tuple

    def __post_init__(self):
        if (not self.actor or not self.team or self.uid <= 0 or not 0 < self.start <= self.end
                or not 0 < self.turn <= self.last_turn or len(self.codes) != 2
                or any(not isinstance(code, str) or len(code) not in (1, 2)
                       or not set(code) <= set(ascii_uppercase[:20]) for code in self.codes)
                or len(self.codes[0]) != len(self.codes[1])):
            raise ValueError("Invalid observation")

    @property
    def agreed(self):
        a, b = self.codes
        return a if a == b else None


def focus(ratings, axis, *, panel=None):
    """Keep the same work sample in both directions. Never treat missing as a technical focus."""
    if axis not in ("M", "O", "MO") or panel not in (None, "A", "B"):
        raise ValueError("Invalid axis or panel")
    labels = tuple("".join(ratings[panel or p]["MO".index(k)] for k in axis) for p in "AB")
    if any(ch in (UNKNOWN, OUTSIDE) for label in labels for ch in label):
        return None
    return labels


def history(rows):
    """Make accidental cross-team pooling and repeated episode weights fail closed."""
    if (len({x.team for x in rows}) > 1 or len({x.uid for x in rows}) != len(rows)
            or len({len(x.codes[0]) for x in rows}) > 1):
        raise ValueError("Use unique episodes in one team")
    return sorted(rows, key=lambda x: (x.end, x.uid))


def windows(rows, total, parts):
    if parts < 2 or total < parts:
        raise ValueError("Invalid clock")
    groups = [defaultdict(list) for _ in range(parts)]
    for x in history(rows):
        if x.end > total:
            continue
        i = (x.start * parts - 1) // total
        if x.end <= (i+1) * total // parts:
            groups[i][x.actor].append(x)
    return groups


def eligible(groups, indices, minimum):
    if minimum < 1:
        raise ValueError("Minimum must be positive")
    return sorted(set.intersection(*({a for a, values in groups[i].items() if len(values) >= minimum}
                                     for i in indices)))


def gain(train, test, actors, *, strength=4):
    """Exact all-permutation gain over reassigning whole test histories, in half Brier points."""
    if len(actors) != len(set(actors)) or strength < 0:
        raise ValueError("Invalid roster or smoothing")
    if len(actors) < 3:
        return None
    values = []
    for panel in (0, 1):
        past = {u: Counter(x.codes[panel] for x in train[u]) for u in actors}
        future = {u: Counter(x.codes[1-panel] for x in test[u]) for u in actors}
        pool = sum(past.values(), Counter())
        if not all(past.values()) or not all(future.values()):
            raise ValueError("Cannot predict empty histories")
        # In the permutation average each future person is equally likely. The
        # squared norm of each forecast cancels. Test-only classes get no mass.
        common = {k: mean(c[k]/c.total() for c in future.values()) for k in pool}
        for u in actors:
            q, y = past[u], future[u]
            values.append(sum((q[k] + strength*pool[k]/pool.total()) / (q.total()+strength)
                              * (y[k]/y.total()-common[k]) for k in pool))
    return 100 * mean(values)


def preferences(group, actors, *, minimum_hits=2, margin=.15):
    """Unique primary code, supported over the rest of the group by both panels."""
    if len(actors) < 3:
        return {}
    result = {}
    for panel in (0, 1):
        counts = {u: Counter(x.codes[panel] for x in group[u]) for u in actors}
        pool = sum(counts.values(), Counter())
        if not all(counts.values()):
            raise ValueError("Missing actor history")
        supported = {}
        for u, c in counts.items():
            top = c.most_common(2)
            k, n = top[0]
            if n < minimum_hits or (len(top) == 2 and top[1][1] == n):
                continue
            others = (pool[k]-n) / (pool.total()-c.total())
            if n/c.total() - others >= margin-1e-12:
                supported[u] = k
        if panel == 0:
            result = supported
        else:
            result = {u: k for u, k in result.items() if supported.get(u) == k}
    return result


def prior(rows, before):
    """No episode touching the cutoff can establish an earlier preference."""
    group = defaultdict(list)
    for x in history(rows):
        if x.end < before:
            group[x.actor].append(x)
    return preferences(group, sorted(u for u, obs in group.items() if len(obs) >= 2))


def measure(rows, total, *, strength=4, minimum=3):
    halves = windows(rows, total, 2)
    people = eligible(halves, (0, 1), minimum)
    first, last = [preferences(h, people) for h in halves]
    stable = {u: k for u, k in first.items() if last.get(u) == k}
    q = windows(rows, total, 4)
    fixed = eligible(q, (0, 2, 3), 1)
    remote = gain(q[0], q[3], fixed, strength=strength)
    recent = gain(q[2], q[3], fixed, strength=strength)
    return dict(actors=people, persistence=gain(*halves, people, strength=strength),
                early=first, late=last, stable=stable,
                distinct=len(set(stable.values())) if len(people) >= 3 else None,
                fixed=fixed, remote=remote, recent=recent,
                recency=recent-remote if recent is not None else None)


def reliability(pairs):
    """Agreement for one axis and dictionary. Include U and X in the initial audit."""
    n = len(pairs)
    a = Counter(x for x, _ in pairs)
    b = Counter(y for _, y in pairs)
    hit = Counter(x for x, y in pairs if x == y)
    observed = hit.total() / n if n else None
    expected = sum(a[t]*b[t] for t in a) / n**2 if n else None
    kappa = (observed-expected)/(1-expected) if n and expected < 1 else None
    classes = {t: dict(A=a[t], B=b[t], hits=hit[t], f1=2*hit[t]/(a[t]+b[t])) for t in sorted(a | b)}
    return dict(n=n, hits=hit.total(), agreement=observed, expected=expected, kappa=kappa, classes=classes)
