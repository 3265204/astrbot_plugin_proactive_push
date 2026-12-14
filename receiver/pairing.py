"""Local-only invitation issuer. The network endpoint only redeems pre-issued tickets."""

import hashlib
import html
import io
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path
from string import Template
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import segno

from .protocol import canonical, pack

TTL = 300


def prepare(store):
    with store.db() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS pairing_tickets (
            scope TEXT NOT NULL, device TEXT NOT NULL, ticket BLOB NOT NULL UNIQUE,
            fingerprint BLOB NOT NULL, expires INTEGER NOT NULL, envelope TEXT NOT NULL,
            PRIMARY KEY(scope,device))""")
        db.execute("DELETE FROM pairing_tickets WHERE expires<=?", (time.time(),))


def _digest(data):
    return hashlib.sha256(data).digest()


def authority(url):
    host = urlsplit(url).netloc
    if not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?", host):
        raise ValueError("invalid receiver origin")
    return host


def issue(store, device):
    """The QR holds a random JWE key, never a reusable device credential."""
    pair = store.cfg.pairing(device)
    host = authority(pair["url"])
    key = secrets.token_urlsafe(32)
    link = f"psync://{host}/v1/pair/{device}#{key}"
    if len(link) > 512:
        raise ValueError("invalid link")
    proof = _digest(key.encode("ascii"))
    expires = int(time.time()) + TTL
    sealed = pack(pair, "pair.1", key)
    prepare(store)
    with store.db(write=True) as db:
        db.execute(
            """INSERT OR REPLACE INTO pairing_tickets
               (scope,device,ticket,fingerprint,expires,envelope) VALUES (?,?,?,?,?,?)""",
            (store.scope, device, _digest(proof), _digest(canonical(pair)), expires, sealed),
        )
    return link, expires


def redeem(store, proof):
    if len(proof) != 32:
        return None
    # Concurrent requests cannot both take the ticket, even across processes.
    with store.db(write=True) as db:
        row = db.execute(
            """DELETE FROM pairing_tickets WHERE scope=? AND ticket=?
               RETURNING device,fingerprint,expires,envelope""",
            (store.scope, _digest(proof)),
        ).fetchone()
        if not row or row["expires"] <= time.time() or row["device"] not in store.members:
            return None
        current = store.cfg.pairing(row["device"])
        if not secrets.compare_digest(row["fingerprint"], _digest(canonical(current))):
            return None
        store.register_device(db, row["device"])
        return row["envelope"]


def show_pairing(store, device, folder):
    link, expires = issue(store, device)
    qr = segno.make_qr(link, error="m")
    template = Template(Path(__file__).with_name("pair_page.html").read_text(encoding="utf-8"))
    page = template.substitute(
        host=html.escape(urlsplit(link).netloc),
        device=html.escape(device),
        qr=html.escape(qr.svg_data_uri(border=4, scale=8, dark="#241f17", light="#ffffff")),
        link=html.escape(link),
        expires=str(expires * 1000),
    )
    filename = "pairing.html" if device == store.device else f"pairing-{device}.html"
    dest = folder / filename
    with NamedTemporaryFile(dir=folder, delete=False) as tmp:
        try:
            tmp.write(page.encode("utf-8"))
            tmp.close()
            os.replace(tmp.name, dest)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    print(f"{device} 的一次性配对码已生成，5 分钟内有效。请在本机打开 {dest}。")
    if sys.stdout.isatty() and (sys.stdout.encoding or "").lower() in ("utf-8", "utf8"):
        # Segno's compact renderer uses a solid block for the light modules.
        # Force light ink on a dark background on both light and dark terminals.
        out = io.StringIO()
        qr.terminal(out=out, compact=True, border=4)
        lines = out.getvalue().splitlines()
        if shutil.get_terminal_size().columns >= len(lines[0]):
            for line in lines:
                print(f"\033[97;40m{line}\033[0m")
