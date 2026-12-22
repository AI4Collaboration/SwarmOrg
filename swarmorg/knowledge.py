"""Checks for temporal evidence of differentiated work and knowledge reuse."""
from collections import defaultdict
from dataclasses import dataclass
import random
from statistics import mean

from swarmorg import specialization as sp


def implementation(edge, producer, consumer, local, reliable):
    """Classify a previously audited, version-bound use. Don't infer use from timing alone.

    Call after relay.Transfer.verify and the external provenance audit. The edge is
    one reader/version. Endpoints can include work with project access. Histories
    for the prospective test must be from comparable successful local work.
    """
    if not edge["passed"]:
        raise ValueError("Unaudited use")
    if (producer.team != consumer.team or producer.team != edge["label"]
            or any(x.team != producer.team for x in local)
            or (producer.uid, consumer.uid) != (edge["source_uid"], edge["consumer_uid"])
            or (producer.actor, consumer.actor) != (edge["writer"], edge["reader"])
            or producer.actor == consumer.actor or producer.end >= consumer.start
            or not 0 < edge["close_seq"] < edge["open_seq"]
            or not 0 < edge["first_contact"] <= consumer.end):
        raise ValueError("Misbound or overlapping use")
    kind = edge["kind"]
    if (kind not in ("edited_code", "copied_input_changed_snapshot", "retest")
            or (edge["version"] == edge["received"]) != (kind == "retest")):
        raise ValueError("Invalid downstream version")
    a, b = producer.agreed, consumer.agreed
    x = sp.prior(local, producer.start).get(producer.actor)
    y = sp.prior(local, min(consumer.start, edge["first_contact"])).get(consumer.actor)
    supported = bool(a and b and a in reliable and b in reliable)
    different = supported and a != b
    return dict(source=a, destination=b, prior_source=x, prior_destination=y,
                supported=supported, different=different, covered=bool(x and y),
                complementary=kind == "edited_code" and different and (a, b) == (x, y))


@dataclass(frozen=True)
class Message:
    team: str
    uid: int
    actor: str
    sent: int
    seq: int
    focus: str
    actionable: bool


@dataclass(frozen=True)
class Receipt:
    uid: int
    team: str
    sender: str
    reader: str
    seq: int
    read: int
    turn: int


def originated(messages, local):
    """Require a successful, agreed, strictly earlier observation by this sender."""
    past = {}
    seen = set()
    team = None
    events = sp.history(local)
    for m in messages:
        team = team or m.team
        if (m.team != team or (events and events[0].team != team)
                or m.uid in seen or min(m.uid, m.sent, m.seq) < 1):
            raise ValueError("Misbound message")
        seen.add(m.uid)
        if m.actionable and m.focus:
            match = next((x for x in reversed(events)
                          if x.actor == m.actor and x.agreed == m.focus and x.end < m.sent), None)
            if match:
                past[m.uid] = match.uid
    return past


def exposures(messages, receipts, local, *, horizon=5):
    """Construct recipient risk sets, with first evidence after an actual read.

    Include only messages with earlier work by their author. Keep all technical
    histories so that the same opportunity rules apply to shuffled contents.
    """
    if horizon < 1:
        raise ValueError("Invalid horizon")
    origin = originated(messages, local)
    index = {m.uid: m for m in messages}
    work = defaultdict(list)
    for x in sp.history(local):
        work[x.actor].append(x)
    seen = set()
    rows = []
    for r in sorted(receipts, key=lambda x: (x.seq, x.reader, x.uid)):
        m = index.get(r.uid)
        if (not m or (m.team, m.actor) != (r.team, r.sender) or r.reader == r.sender
                or r.seq <= m.seq or r.read <= m.sent or r.turn <= 0 or (r.uid, r.reader) in seen):
            raise ValueError("Invalid or duplicate receipt")
        seen.add((r.uid, r.reader))
        if r.uid not in origin:
            continue
        prior, possible, future = set(), set(), {}
        for x in work[r.reader]:
            if x.turn <= r.turn or x.start <= r.read:
                possible.update(x.codes)
                if x.agreed:
                    prior.add(x.agreed)
            elif x.turn <= r.turn + horizon and x.last_turn <= r.turn + horizon and x.agreed:
                future.setdefault(x.agreed, x.uid)
        rows.append(dict(team=m.team, sender=m.actor, reader=r.reader,
                         uid=m.uid, origin=origin[m.uid], focus=m.focus, sent=m.sent,
                         read=r.read, seq=r.seq, turn=r.turn,
                         prior=prior, possible=possible, future=future))
    return rows


def uptake(rows, *, mapping=None, strict=False):
    """Attribute once to the first eligible exposure, including failures and censoring."""
    seen = set()
    for r in rows:
        k = r["focus"] if mapping is None else mapping[r["uid"]]
        key = r["team"], r["reader"], k
        if key in seen:
            continue
        seen.add(key)
        known = k in r["possible" if strict else "prior"]
        observed = bool(r["future"])
        yield dict(team=r["team"], sender=r["sender"], reader=r["reader"], focus=k,
                   message=r["uid"], read=r["read"], known=known, observed=observed,
                   consumer=None if known else r["future"].get(k))


def permutation(groups, *, draws=2000, seed=0, strict=False):
    """Shuffle content among eligible read messages within team, preserving broadcasts.

    This tests time/topic specificity conditional on eligibility. It is not a
    treatment randomization or a model of how a particular sender chooses topics.
    """
    if draws < 1:
        raise ValueError("Invalid number of draws")
    rng = random.Random(seed)
    totals = [0] * draws
    observed = movable = changing = 0
    teams = set()
    for rows in groups:
        if not rows:
            continue
        team = rows[0]["team"]
        if team in teams or any(x["team"] != team for x in rows):
            raise ValueError("Expected one group per team")
        teams.add(team)
        labels = {r["uid"]: r["focus"] for r in rows}
        codes = list(labels.values())
        def hits(mapping):
            return sum(x["consumer"] is not None for x in uptake(rows, mapping=mapping, strict=strict))
        n = hits(labels)
        observed += n
        if len(set(codes)) < 2:
            totals = [v+n for v in totals]
            continue
        movable += 1
        different = False
        for i in range(draws):
            rng.shuffle(codes)
            value = hits(dict(zip(labels, codes, strict=True)))
            different |= value != n
            totals[i] += value
        changing += int(different)
    ordered = sorted(totals)
    return dict(hits=observed, expected=mean(totals), teams=len(teams), movable=movable,
                changing=changing, interval=[ordered[int((draws-1)*p)] for p in (.025, .975)],
                upper_p=(1+sum(v >= observed for v in totals))/(draws+1))
