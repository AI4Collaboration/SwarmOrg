"""In-container mail.py source with atomic delivery + append-only causal receipt logs (zero strace required)."""

MAIL_PY = r'''"""Read your mailbox or send one message to a chosen address."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time
import uuid

MAIL = Path("/var/tmp/exports/messages")
RECEIPTS = MAIL / ".receipts"


def _log_receipt(actor: str, record: dict) -> None:
    try:
        path = RECEIPTS / f"{actor}.jsonl"
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    send = commands.add_parser("send")
    send.add_argument("recipient")
    send.add_argument("text")
    commands.add_parser("inbox")
    args = parser.parse_args()

    addresses = {p.name: p for p in MAIL.iterdir() if p.is_dir() and p.name != "all" and not p.name.startswith(".")}
    own = next(p for p in addresses.values() if p.stat().st_gid == os.getgid())
    public = MAIL / "all"
    if args.command == "inbox":
        paths = sorted((*own.glob("*.json"), *public.glob("*.json")), key=lambda p: p.name)
        seen = []
        for path in paths:
            raw = path.read_text()
            print(raw)
            try:
                msg = json.loads(raw)
                seen.append({"id": msg.get("id"), "sender": msg.get("sender"), "recipient": msg.get("recipient")})
            except Exception:
                pass
        _log_receipt(own.name, {"t_ns": time.time_ns(), "op": "inbox", "actor": own.name, "messages": seen})
        return
    target = public if args.recipient == "all" else addresses.get(args.recipient)
    if target is None:
        parser.error("Unknown recipient")
    mid = f"{time.time_ns()}-{uuid.uuid4().hex}"
    message = {"id": mid, "sender": own.name, "recipient": target.name, "text": args.text}
    fd, tmp = tempfile.mkstemp(dir=target)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(message, f)
            f.write("\n")
            os.fchmod(f.fileno(), 0o644 if target == public else 0o640)
        os.replace(tmp, target / (mid + ".json"))
    finally:
        Path(tmp).unlink(missing_ok=True)
    _log_receipt(own.name, {
        "t_ns": time.time_ns(), "op": "send", "actor": own.name,
        "id": mid, "recipient": target.name, "bytes": len(args.text.encode("utf-8")),
    })
    print(mid)


if __name__ == "__main__":
    main()
'''
