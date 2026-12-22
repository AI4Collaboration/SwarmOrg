"""Static, past-only evidence about scripts. Never import or run an archived program."""
import argparse
import ast
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from functools import lru_cache
import json
from pathlib import Path
import posixpath
import random
import re
import shlex

from swarmorg import episodes, evidence, interaction, semantic
from swarmorg.scoring import unique_fields

# Limited shell syntax on purpose. A visible ancestor is not a runtime snapshot.
HERE = re.compile(r"""<<\s*(['"]?)([a-zA-Z_]\w*)\1""")
TARGET = re.compile(r"""(>>?)\s*['"]?([a-zA-Z0-9_./-]+\.(?:py|sh|js|rb))\b""")
RUNTIME = re.compile(r"(?:python[\d.]*|pypy\d*|bash|sh|node|ruby)$")
SCRIPT = re.compile(r"[\w./-]+\.(?:py|sh|js|rb)$")
LIMIT = 64000


def path_of(name, cwd):
    if not isinstance(name, str) or not SCRIPT.fullmatch(name):
        return None
    if not cwd and not name.startswith("/"):
        return None
    path = posixpath.normpath(posixpath.join(cwd or "/", name))
    return path if path.startswith(("/workspace/", "/tmp/", "/var/tmp/")) else None


def symbol(expr):
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        prefix = symbol(expr.value)
        return (prefix + "." if prefix else "") + expr.attr
    return ""


@lru_cache(maxsize=1024)
def facts(source):
    """Bounded structural summary. Omit literal values, comments, paths and docstrings."""
    try:
        tree = ast.parse(source)
    except (ValueError, SyntaxError, RecursionError, OverflowError):
        return "static identifiers " + " ".join(dict.fromkeys(re.findall(
            r"\b([A-Za-z_]\w{2,32})\s*\(", source)))[:270]
    calls, defs, loops, tests, names, io = [], [], [], [], [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            call = symbol(node.func)
            if call:
                calls.append(call)
            if call.endswith(("open", "read_text", "write_text", "load", "save", "dump", "read", "write")):
                op = call.rsplit(".", 1)[-1]
                if op == "open" and len(node.args) > 1:
                    mode = getattr(node.args[1], "value", "")
                    if isinstance(mode, str) and re.fullmatch(r"[waxrb+]{1,3}", mode):
                        op += "(" + mode + ")"
                io.append(op)
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            defs.append(node.name)
        elif isinstance(node, (ast.For, ast.comprehension)):
            loops.append(symbol(node.target) or "tuple")
        elif isinstance(node, ast.While):
            loops.append("while")
        elif isinstance(node, (ast.If, ast.Assert)):
            tests.append("/".join(n.id for n in ast.walk(node.test) if isinstance(n, ast.Name))[:50])
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.append(node.id)

    def shorten(words, length):
        return " ".join(dict.fromkeys(x for x in words if x))[:length]

    out = [("definitions", defs, 75), ("loop variables", loops, 68), ("I/O", io, 70),
           ("calls", calls, 240), ("conditions", tests, 100), ("assigned", names, 118)]
    return " | ".join(k + " " + shorten(v, n) for k, v, n in out if v)


@dataclass(frozen=True)
class Record:
    text: str
    ancestor: bool = False


def edits(script, cwd, files, ok):
    """Follow literal paths and straight-line Python text copies. Never evaluate expressions."""
    try:
        tree = ast.parse(script)
    except (SyntaxError, RecursionError, ValueError, OverflowError):
        # A malformed writer can still be mutating a prior file.
        for path in list(files):
            if path in script:
                files.pop(path)
        return
    env = {}

    def follow(node, depth=0):
        if depth > 16:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            base = follow(node.value, depth+1)
            return Record(base.text, True) if isinstance(base, Record) else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            sides = [follow(n, depth+1) for n in (node.left, node.right)]
            sources = {x.text for x in sides if isinstance(x, Record)}
            return Record(sources.pop(), True) if len(sources) == 1 else None
        if not isinstance(node, ast.Call):
            return None
        name = symbol(node.func)
        if name in ("open", "Path", "pathlib.Path") and node.args:
            return follow(node.args[0], depth+1)
        if isinstance(node.func, ast.Attribute):
            base = follow(node.func.value, depth+1)
            if node.func.attr in ("read", "read_text"):
                return files.get(path_of(base, cwd))
            if node.func.attr == "replace" and isinstance(base, Record):
                return Record(base.text, True)
        return None

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            val = follow(stmt.value)
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    env[target.id] = val
        for n in ast.walk(stmt):
            if not isinstance(n, ast.Call) or not isinstance(n.func, ast.Attribute):
                continue
            if n.func.attr not in ("write", "write_text", "write_bytes", "unlink"):
                continue
            path = path_of(follow(n.func.value), cwd)
            if not path:
                continue
            val = follow(n.args[0]) if n.args else None
            if isinstance(val, Record):
                files[path] = Record(val.text, True)
            elif ok and isinstance(val, str) and len(val) <= LIMIT and isinstance(stmt, ast.Expr):
                files[path] = Record(val, True)
            else:
                files.pop(path, None)


def observe(files, command, ok):
    """Collect call-site evidence in command order. Each shell starts in its own workspace."""
    cwd, out = "/workspace", []
    lines = iter(command.splitlines())
    for line in lines:
        hit = HERE.search(line)
        body = None
        if hit:
            chunks = []
            for part in lines:
                if part.strip() == hit[2]:
                    body = "\n".join(chunks)
                    break
                chunks.append(part)
            line = line[:hit.start()] + " " + line[hit.end():]
        try:
            lex = shlex.shlex(line, posix=True, punctuation_chars=";&|")
            lex.whitespace_split = True
            tokens = list(lex)
        except ValueError:
            continue
        args = []
        for word in tokens + [";"]:
            if not re.fullmatch("[;&|]+", word):
                args.append(word)
                continue
            cmd, args = args, []
            if not cmd:
                continue
            while cmd and ("=" in cmd[0] or cmd[0] in ("time", "env", "timeout") or cmd[0].isdigit()):
                cmd = cmd[1:]
            if not cmd:
                continue
            exe = posixpath.basename(cmd[0])
            if exe == "cd":
                cwd = (posixpath.normpath(posixpath.join(cwd or "/", cmd[1]))
                       if len(cmd) == 2 and re.fullmatch(r"[\w./-]+", cmd[1]) and
                       (cwd or cmd[1].startswith("/")) else None)
                continue
            dest = TARGET.search(" ".join(cmd))
            target = path_of(dest[2], cwd) if dest else None
            if exe == "cat" and target and body is not None:
                old = files.get(target)
                text = (old.text + "\n" if old and dest[1] == ">>" else "") + body
                # A failing compound command can still show a proposed script definition.
                # Keep uncertain provenance separate from clean literal observations.
                if len(text) <= LIMIT and (dest[1] != ">>" or old):
                    files[target] = Record(text, not ok or dest[1] == ">>" or not hit[1])
                else:
                    files.pop(target, None)
                continue
            if exe in ("cp", "mv") and len(cmd) >= 3:
                src, dst = [path_of(x, cwd) for x in cmd[-2:]]
                if dst:
                    if ok and src in files:
                        files[dst] = files[src]
                    else:
                        files.pop(dst, None)
                if exe == "mv":
                    files.pop(src, None)
                continue
            if exe in ("rm", "unlink"):
                for name in cmd[1:]:
                    files.pop(path_of(name, cwd), None)
                continue
            if exe in ("sed", "perl"):
                paths = [path_of(x, cwd) for x in cmd[1:] if not x.startswith(">")]
                src = next((k for k in paths if k and k != target), None)
                target = target or (src if any(x.startswith("-i") for x in cmd) else None)
                if target and ok and src in files:
                    files[target] = Record(files[src].text, True)
                elif target:
                    files.pop(target, None)
                continue
            if target:
                files.pop(target, None)
            if RUNTIME.fullmatch(exe):
                if body is not None and (exe.startswith(("python", "pypy")) and
                                         (len(cmd) == 1 or "-" in cmd)):
                    edits(body, cwd, files, ok)
                    continue
                if "-c" in cmd or "-m" in cmd:
                    continue
                entry = next((v for v in cmd[1:] if not v.startswith("-")), "")
            elif cmd[0].startswith((".", "/")):
                entry = cmd[0]
            else:
                continue
            path = path_of(entry, cwd)
            if path:
                out.append((path, files.get(path)))
    return out


def histories(commands):
    """No cross-actor state, future snapshots or external source reads."""
    state, index = defaultdict(dict), {}
    for (actor, turn), calls in sorted(commands.items()):
        for j, (_, _, cmd, ok) in enumerate(calls):
            index[actor, turn, j] = observe(state[actor], cmd, ok)
    return index


def enrich(path, reg):
    commands = semantic._observations(path, reg)[0]
    index = histories(commands)
    for kind, ev, snippet, total in semantic.excerpts(path, reg):
        if kind == "message":
            continue
        visible, signatures, calls, skipped = {}, [], [], 0
        for turn in range(ev.turn, ev.last_turn+1):
            for j, (_, _, cmd, _) in enumerate(commands.get((ev.actor, turn), [])):
                if bool(episodes.labels(cmd)) != (kind == "local"):
                    continue
                signatures.append(semantic.digest(cmd.strip()))
                for target, rec in index[ev.actor, turn, j]:
                    calls.append(semantic.digest(target))
                    if rec:
                        visible[semantic.digest(rec.text)] = rec
                    else:
                        skipped += 1
        if len(signatures) != ev.commands:
            raise ValueError("Context and work boundaries disagree")
        notes = []
        for rec in list(visible.values())[:2]:
            desc = "possible ancestor (edits or uncertain write)" if rec.ancestor else "visible source"
            notes.append(desc + " | " + facts(rec.text))
        # Context is an appendix. Never shorten the original masked observation to make room.
        suffix = semantic.mask(" || ".join(notes), limit=960) if notes else ""
        meta = dict(calls=len(calls), unresolved=skipped, ancestors=sum(r.ancestor for r in visible.values()),
                    scripts=list(visible), targets=sorted(set(calls)), command=semantic.digest(signatures))
        yield kind, ev, snippet, suffix, total, meta


def prepare(root, output, *, seed, batch_size=18, control_fraction=.25):
    """Build two masked work panels, plus separately batched no-context replications."""
    if not 1 <= batch_size <= 64 or not 0 <= control_fraction <= 1:
        raise ValueError("Invalid preparation parameters")
    plan = json.loads((root / "plan.json").read_bytes(), object_pairs_hook=unique_fields)
    if plan["measurement_sha256"] != evidence.file_sha256(Path(episodes.__file__)):
        raise ValueError("Use original episode extractor")
    ledger, inputs, roster, image, seen = [], [], [], None, set()
    for pair, arm, folder in interaction.cells(root, plan):
        path, reg, report = interaction.verify(folder, pair, arm, plan, image)
        image, sha = reg["sandbox"]["image_id"], report["archive_sha256"]
        if sha in seen:
            raise ValueError("Repeated archive")
        seen.add(sha)
        roster.append(dict(pair=pair["pair_id"], arm=arm, sha=sha, responses=report["usage"]["responses"]))
        for kind, ev, raw, suffix, n, meta in enrich(path, reg):
            if n != roster[-1]["responses"]:
                raise ValueError("Unexpected archive clock")
            enhanced = raw + (" || Static context for invoked file: " + suffix if suffix else "")
            i = len(ledger)
            common = dict(sha=sha, event=asdict(ev), context=meta, raw_hash=semantic.digest(raw))
            ledger.append(dict(common, source=kind, text_hash=semantic.digest(enhanced)))
            inputs.append(enhanced)
            if suffix and random.Random(f"{seed}:{sha}:{ev.start}").random() < control_fraction:
                ledger.append(dict(common, source="control", twin=i, text_hash=semantic.digest(raw)))
                inputs.append(raw)
    jobs = []
    for panel in "AB":
        rng = random.Random(f"{seed}:{panel}")
        for control in (False, True):
            indices = [i for i, row in enumerate(ledger) if (row["source"] == "control") == control]
            rng.shuffle(indices)
            for j in range(0, len(indices), batch_size):
                ix = indices[j:j+batch_size]
                batch = []
                for i in ix:
                    k = f"{rng.getrandbits(64):016x}"
                    ledger[i][panel] = k
                    batch.append([k, inputs[i]])
                jobs.append(dict(panel=panel, kind="work", items=batch))
    random.Random(f"{seed}:jobs").shuffle(jobs)
    if len({r[p] for p in "AB" for r in ledger}) != 2*len(ledger):
        raise ValueError("Overlapping IDs")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    evidence.write_json(output / "jobs.json", jobs)
    evidence.write_json(output / "local-key.json", dict(schema=semantic.SCHEMA, plan_sha=semantic.digest(plan),
                        roster=roster, ledger=ledger, jobs_sha=semantic.digest(jobs), mode="static-context-v1"))
    return Counter(r["source"] for r in ledger)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument("--seed", type=int, required=True)
    cli.add_argument("--control-fraction", type=float, default=.25)
    args = cli.parse_args()
    if args.out.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        cli.error("Keep masked evidence outside the repository")
    print(prepare(args.root, args.out, seed=args.seed, control_fraction=args.control_fraction))
