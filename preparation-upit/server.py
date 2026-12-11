import json
import os
import re
import sqlite3
from contextlib import closing
from http import HTTPStatus
from ipaddress import ip_address, ip_network
from pathlib import Path
from uuid import UUID, uuid5
from wsgiref.simple_server import make_server

from integrations import reserve_prefix, send_to_generator


ROOT = Path(__file__).parent
DB = Path(os.getenv("PREPARATION_DB", "preparation.sqlite3"))
TYPES = ("FTTO", "FTTH", "FTTB", "FTTE", "4G", "5G")
MAX_ROUTERS = 12
STATIC = {"/": ("index.html", "text/html"), "/ui.css": ("ui.css", "text/css"),
          "/ui.js": ("ui.js", "text/javascript"), "/inventory/": ("inventory.html", "text/html"),
          "/inventory.js": ("inventory.js", "text/javascript")}
SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (siren TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sites (
    id INTEGER PRIMARY KEY AUTOINCREMENT, siren TEXT NOT NULL REFERENCES clients(siren),
    name TEXT NOT NULL, UNIQUE(siren, name COLLATE NOCASE)
);
CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY AUTOINCREMENT, site_id INTEGER NOT NULL REFERENCES sites(id),
    submission TEXT NOT NULL UNIQUE, dossier TEXT
);
CREATE TABLE IF NOT EXISTS access_counters (kind TEXT PRIMARY KEY, last_number INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS group_stock (id INTEGER PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS access_stock (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, label TEXT NOT NULL,
    link_id INTEGER REFERENCES links(id)
);
CREATE TABLE IF NOT EXISTS router_stock (
    serial TEXT PRIMARY KEY, label TEXT NOT NULL,
    link_id INTEGER REFERENCES links(id)
);
CREATE TABLE IF NOT EXISTS batches (
    submission TEXT PRIMARY KEY, link_ids TEXT NOT NULL
);
"""


def connect():
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def identifier(prefix, number):
    return f"UPIT-{prefix}-{int(number):09d}"


def initialize():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as db, db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        migrate_access_ids(db)
        if db.execute("PRAGMA user_version").fetchone()[0] >= 1:
            return
        db.execute("INSERT OR IGNORE INTO group_stock SELECT id, '' FROM links")
        for row in db.execute("SELECT id, dossier FROM links WHERE dossier IS NOT NULL"):
            dossier = json.loads(row["dossier"])
            db.executemany("INSERT OR IGNORE INTO access_stock VALUES (?, ?, '', ?)", (
                (item["id"], item["type"], row["id"]) for item in dossier["access"]
            ))
            db.executemany("INSERT OR IGNORE INTO router_stock VALUES (?, '', ?)", (
                (router["serial"].upper(), row["id"]) for router in dossier["routers"]
            ))
            pending_vrrp = [
                request for request in dossier["reservations"]
                if request["type"] == "vrrp" and request["status"] == "pending" and request["prefix"] != 30
            ]
            if pending_vrrp:
                for request in pending_vrrp:
                    request["prefix"] = 30
                    request.pop("error", None)
                for router in dossier["routers"]:
                    router["reservations"] = dossier["reservations"]
                db.execute("UPDATE links SET dossier=? WHERE id=?", (json.dumps(dossier), row["id"]))
        db.execute("PRAGMA user_version=1")


def migrate_access_ids(db):
    existing = {row["kind"] for row in db.execute("SELECT kind FROM access_counters")}
    counters = dict.fromkeys(set(TYPES) - existing, 0)
    if not counters:
        return
    dossiers = [(row["id"], json.loads(row["dossier"])) for row in db.execute(
        "SELECT id, dossier FROM links WHERE dossier IS NOT NULL ORDER BY id"
    )]
    for _, dossier in dossiers:
        for access in dossier["access"]:
            kind = access["type"]
            if kind in counters:
                number = int(access["id"].rsplit("-", 1)[1])
                counters[kind] = max(counters[kind], number)
    used = {kind: set() for kind in counters}
    for dossier_id, dossier in dossiers:
        changed = False
        for access in dossier["access"]:
            kind = access["type"]
            if kind not in counters:
                continue
            number = int(access["id"].rsplit("-", 1)[1])
            if number in used[kind]:
                counters[kind] += 1
                number = counters[kind]
            used[kind].add(number)
            new_id = identifier(kind, number)
            changed |= access["id"] != new_id
            access["id"] = new_id
        if changed:
            for index, router in enumerate(dossier.get("routers", [])):
                router["access"] = [row for row in dossier["access"] if row["router"] == index]
            db.execute("UPDATE links SET dossier=? WHERE id=?", (json.dumps(dossier), dossier_id))
    db.executemany("INSERT INTO access_counters VALUES (?, ?)", counters.items())


def numbering():
    with closing(connect()) as db, db:
        db.execute("BEGIN")
        sequences = dict(db.execute("SELECT name, seq FROM sqlite_sequence"))
        counters = {kind: number + 1 for kind, number in db.execute("SELECT * FROM access_counters")}
        next_group = db.execute("SELECT COALESCE(MAX(id), 0)+1 FROM group_stock").fetchone()[0]
    return {"site": sequences.get("sites", 0) + 1, "link": next_group,
            "access": {kind: {"prefix": kind, "next": counters[kind]} for kind in TYPES}}


def required_text(value, label, limit=120):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{label} requis, {limit} caractères maximum.")
    return value.strip()


def prefix(value, label, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} doit être compris entre /{low} et /{high}.")
    return value


def validate(payload):
    if not isinstance(payload, dict):
        raise ValueError("Objet JSON attendu.")
    name = required_text(payload.get("client"), "Nom du client")
    siren = required_text(payload.get("siren"), "SIREN", 16).replace(" ", "")
    if not re.fullmatch(r"[0-9]{9}", siren):
        raise ValueError("Le SIREN doit comporter neuf chiffres.")
    site = required_text(payload.get("site"), "Site")
    submission = required_text(payload.get("submission"), "Identifiant de soumission", 36)
    if not re.fullmatch(r"[a-f0-9-]{36}", submission):
        raise ValueError("Identifiant de soumission invalide.")
    serials = payload.get("serials")
    if not isinstance(serials, list) or not 1 <= len(serials) <= MAX_ROUTERS:
        raise ValueError(f"Saisis entre un et {MAX_ROUTERS} routeurs.")
    serials = [required_text(value, "Numéro de série", 64).upper() for value in serials]
    if len(set(serials)) != len(serials):
        raise ValueError("Les routeurs doivent avoir des numéros de série distincts.")
    access = payload.get("access")
    if not isinstance(access, list) or not 1 <= len(access) <= 12:
        raise ValueError("Ajoute entre un et douze accès Internet.")
    links = []
    for row in access:
        if not isinstance(row, dict):
            raise ValueError("Accès Internet invalide.")
        kind = row.get("type")
        router = row.get("router")
        if not isinstance(kind, str) or kind not in TYPES or type(router) is not int or not 0 <= router < len(serials):
            raise ValueError("Choisis un type d’accès et un routeur valide pour chaque lien.")
        links.append({"type": kind, "router": router, "reference": serials[router]})
    vrrp = payload.get("vrrp") is True
    primary = payload.get("primary", 0) if vrrp else None
    if vrrp and (len(serials) < 2 or type(primary) is not int or not 0 <= primary < len(serials)):
        raise ValueError("Le VRRP nécessite au moins deux routeurs et un routeur primaire valide.")
    if not vrrp and len({link["router"] for link in links}) != len(serials):
        raise ValueError("Affecte au moins un accès Internet à chaque routeur.")
    lan = ip_network(required_text(payload.get("lan"), "Réseau LAN"), strict=True)
    start = ip_address(required_text(payload.get("range_start"), "Début de plage"))
    end = ip_address(required_text(payload.get("range_end"), "Fin de plage"))
    if lan.version != 4 or start not in lan or end not in lan or start > end:
        raise ValueError("La plage IPv4 doit être ordonnée et comprise dans le réseau LAN.")
    if lan.prefixlen < 31 and (start == lan.network_address or end == lan.broadcast_address):
        raise ValueError("La plage LAN doit contenir uniquement des adresses utilisables.")
    public = payload.get("public_prefix")
    if public is not None:
        prefix(public, "Préfixe public", 1, 32)
    supervision = prefix(payload.get("supervision_prefix"), "Préfixe de supervision", 1, 32)
    return name, siren, site, submission, serials, links, primary, str(lan), str(start), str(end), public, supervision


def ensure_site(db, client, siren, site):
    db.execute("INSERT OR IGNORE INTO clients VALUES (?, ?)", (siren, client))
    stored = db.execute("SELECT name FROM clients WHERE siren=?", (siren,)).fetchone()["name"]
    if stored.casefold() != client.casefold():
        raise ValueError(f"Ce SIREN est déjà associé à « {stored} ».")
    db.execute("INSERT INTO sites(siren, name) SELECT ?, ? WHERE NOT EXISTS "
               "(SELECT 1 FROM sites WHERE siren=? AND name=? COLLATE NOCASE)",
               (siren, site, siren, site))
    return db.execute(
        "SELECT id, name FROM sites WHERE siren=? AND name=? COLLATE NOCASE", (siren, site)
    ).fetchone()


def new_group(db, label):
    return db.execute("INSERT INTO group_stock(label) VALUES (?)", (label,)).lastrowid


def new_access(db, kind, label):
    number = db.execute(
        "UPDATE access_counters SET last_number=last_number+1 WHERE kind=? RETURNING last_number", (kind,)
    ).fetchone()[0]
    access_id = identifier(kind, number)
    db.execute("INSERT INTO access_stock(id, kind, label) VALUES (?, ?, ?)", (access_id, kind, label))
    return access_id


def persist_dossier(db, data, site_id, link_id, access_ids):
    client, siren, site, submission, serials, access, primary, lan, start, end, public, supervision = data
    vrrp = primary is not None
    db.execute("INSERT INTO links(id,site_id,submission) VALUES (?,?,?)", (link_id, site_id, submission))
    for row, access_id in zip(access, access_ids, strict=True):
        if not db.execute("UPDATE access_stock SET link_id=? WHERE id=? AND link_id IS NULL",
                          (link_id, access_id)).rowcount:
            raise ValueError(f"L’accès {access_id} est déjà affecté ou introuvable.")
        row["id"] = access_id
    for serial in serials:
        if not db.execute("UPDATE router_stock SET link_id=? WHERE serial=? AND link_id IS NULL",
                          (link_id, serial)).rowcount:
            raise ValueError(f"Le routeur {serial} est déjà affecté ou introuvable.")
    reservations = [{"type": "supervision", "prefix": supervision, "status": "pending", "network": None}]
    if public is not None:
        reservations.insert(0, {"type": "public", "prefix": public, "status": "pending", "network": None})
    if vrrp:
        reservations.append({"type": "vrrp", "prefix": 30, "status": "pending", "network": None})
    network = {"cidr": lan, "range_start": start, "range_end": end}
    routers = [{
        "serial": serial, "access": [row for row in access if row["router"] == index],
        "vrrp": vrrp, "lan": network, "reservations": reservations,
        "vrrp_role": ("primary" if index == primary else "backup") if vrrp else None,
    } for index, serial in enumerate(serials)]
    dossier = {"client": {"id": identifier("CUST", siren), "name": client, "siren": siren},
               "site": {"id": identifier("SITE", site_id), "name": site},
               "link": identifier("LINK", link_id), "lan": network, "vrrp": vrrp,
               "access": access, "routers": routers, "reservations": reservations}
    db.execute("UPDATE links SET dossier=? WHERE id=?", (json.dumps(dossier), link_id))
    return submission, dossier


def create_dossier(payload):
    data = validate(payload)
    name, siren, site, submission, serials, access, *_ = data
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT dossier FROM links WHERE submission=?", (submission,)).fetchone()
        if previous:
            return json.loads(previous["dossier"])
        site_record = ensure_site(db, name, siren, site)
        db.executemany("INSERT OR IGNORE INTO router_stock(serial,label) VALUES (?, '')", ((s,) for s in serials))
        link_id = new_group(db, "")
        access_ids = [new_access(db, row["type"], "") for row in access]
        _, dossier = persist_dossier(db, data, site_record["id"], link_id, access_ids)
    return dossier


def catalog():
    with closing(connect()) as db:
        clients = {}
        for row in db.execute("""SELECT c.siren,c.name AS client,s.id,s.name AS site
                                 FROM clients c LEFT JOIN sites s ON s.siren=c.siren
                                 ORDER BY c.name,s.name"""):
            client = clients.setdefault(row["siren"], {"name": row["client"], "siren": row["siren"], "sites": []})
            if row["id"] is not None:
                client["sites"].append({"name": row["site"], "id": identifier("SITE", row["id"])})
        return list(clients.values())


def inventory():
    with closing(connect()) as db, db:
        db.execute("BEGIN")
        sites = [dict(row) for row in db.execute(
            "SELECT sites.id, sites.name, clients.siren, clients.name AS client "
            "FROM sites JOIN clients USING(siren) ORDER BY clients.name, sites.name"
        )]
        groups = [dict(row) for row in db.execute(
            "SELECT group_stock.id, label, site_id FROM group_stock LEFT JOIN links USING(id) ORDER BY group_stock.id"
        )]
        access = [dict(row) for row in db.execute("SELECT * FROM access_stock ORDER BY id")]
        routers = [dict(row) for row in db.execute("SELECT * FROM router_stock ORDER BY serial")]
    for row in sites:
        row["code"] = identifier("SITE", row["id"])
    for row in groups:
        row["code"] = identifier("LINK", row["id"])
    return {"sites": sites, "groups": groups, "access": access, "routers": routers, "types": TYPES}


def register_resource(payload):
    if not isinstance(payload, dict):
        raise ValueError("Objet JSON attendu.")
    kind = payload.get("resource")
    label = required_text(payload["label"], "Libellé") if payload.get("label") else ""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if kind == "site":
            client = required_text(payload.get("client"), "Nom du client")
            siren = required_text(payload.get("siren"), "SIREN", 16).replace(" ", "")
            if not re.fullmatch(r"[0-9]{9}", siren):
                raise ValueError("Le SIREN doit comporter neuf chiffres.")
            site = ensure_site(db, client, siren, required_text(payload.get("site"), "Site"))
            return {"id": identifier("SITE", site["id"])}
        if kind == "group":
            return {"id": identifier("LINK", new_group(db, label))}
        if kind == "access":
            access_type = payload.get("type")
            if access_type not in TYPES:
                raise ValueError("Choisis un type d’accès.")
            return {"id": new_access(db, access_type, label)}
        if kind == "router":
            serial = required_text(payload.get("serial"), "Numéro de série", 64).upper()
            if not db.execute("INSERT OR IGNORE INTO router_stock(serial,label) VALUES (?,?)",
                              (serial, label)).rowcount:
                raise ValueError("Ce numéro de série existe déjà.")
            return {"id": serial}
    raise ValueError("Type de ressource inconnu.")


def create_batch(payload):
    if not isinstance(payload, dict):
        raise ValueError("Objet JSON attendu.")
    submission = required_text(payload.get("submission"), "Identifiant de soumission", 36)
    if not re.fullmatch(r"[a-f0-9-]{36}", submission):
        raise ValueError("Identifiant de soumission invalide.")
    try:
        batch_uuid = UUID(submission)
    except ValueError:
        raise ValueError("Identifiant de soumission invalide.") from None
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT link_ids FROM batches WHERE submission=?", (submission,)).fetchone()
        if previous:
            records = [db.execute("SELECT submission, dossier FROM links WHERE id=?", (link_id,)).fetchone()
                       for link_id in json.loads(previous["link_ids"])]
            return [(row["submission"], json.loads(row["dossier"])) for row in records]
        site = db.execute(
            "SELECT sites.*, clients.name AS client FROM sites JOIN clients USING(siren) WHERE sites.id=?",
            (payload.get("site_id") if type(payload.get("site_id")) is int else None,),
        ).fetchone()
        if not site:
            raise ValueError("Choisis un site dans l’inventaire.")
        groups = payload.get("groups")
        if not isinstance(groups, list) or not 1 <= len(groups) <= 12:
            raise ValueError("Choisis entre un et douze groupes.")
        created = []
        link_ids = []
        for group in groups:
            if not isinstance(group, dict) or type(group.get("id")) is not int:
                raise ValueError("Choisis un groupe de liens.")
            link_id = group["id"]
            if not db.execute(
                "SELECT id FROM group_stock WHERE id=? AND id NOT IN (SELECT id FROM links)", (link_id,)
            ).fetchone():
                raise ValueError(f"{identifier('LINK', link_id)} est déjà affecté ou introuvable.")
            selected = group.get("access")
            if not isinstance(selected, list) or not 1 <= len(selected) <= 12:
                raise ValueError("Choisis entre un et douze accès par groupe.")
            access, access_ids = [], []
            for entry in selected:
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                    raise ValueError("Choisis un accès Internet.")
                row = db.execute("SELECT kind FROM access_stock WHERE id=? AND link_id IS NULL",
                                 (entry["id"],)).fetchone()
                if not row:
                    raise ValueError(f"L’accès {entry['id']} est déjà affecté ou introuvable.")
                access.append({"type": row["kind"], "router": entry.get("router")})
                access_ids.append(entry["id"])
            data = validate({
                **group, "access": access, "client": site["client"], "site": site["name"], "siren": site["siren"],
                "submission": str(uuid5(batch_uuid, str(link_id))), "lan": payload.get("lan"),
                "range_start": payload.get("range_start"), "range_end": payload.get("range_end"),
                "supervision_prefix": payload.get("supervision_prefix"),
            })
            created.append(persist_dossier(db, data, site["id"], link_id, access_ids))
            link_ids.append(link_id)
        db.execute("INSERT INTO batches VALUES (?,?)", (submission, json.dumps(link_ids)))
    return created


def sync_dossier(dossier, submission):
    def save():
        for router in dossier["routers"]:
            router["reservations"] = dossier["reservations"]
        with closing(connect()) as db, db:
            db.execute("UPDATE links SET dossier=? WHERE submission=?", (json.dumps(dossier), submission))

    for reservation in dossier["reservations"]:
        if reservation["status"] != "reserved":
            reserve_prefix(dossier, reservation, submission, save)
    send_to_generator(dossier, submission, save)
    save()
    return dossier


def read_payload(env):
    if env.get("CONTENT_TYPE", "").split(";")[0] != "application/json":
        raise ValueError("Les demandes doivent être au format JSON.")
    length = int(env.get("CONTENT_LENGTH") or "0")
    if not 0 < length <= 32768:
        raise ValueError("Taille de la demande invalide.")
    return json.loads(env["wsgi.input"].read(length))


def application(env, respond):
    method, path = env["REQUEST_METHOD"], env["PATH_INFO"]
    status = 200
    content_type = "application/json"
    try:
        if method == "GET" and path in STATIC:
            filename, content_type = STATIC[path]
            body = (ROOT / filename).read_bytes()
        elif method == "GET" and path == "/api/catalog":
            body = json.dumps(catalog()).encode()
        elif method == "GET" and path == "/api/numbering":
            body = json.dumps(numbering()).encode()
        elif method == "GET" and path == "/api/inventory":
            body = json.dumps(inventory()).encode()
        elif method == "POST" and path == "/api/inventory":
            status = 201
            body = json.dumps(register_resource(read_payload(env))).encode()
        elif method == "POST" and path == "/api/batches":
            dossiers = [sync_dossier(dossier, submission)
                        for submission, dossier in create_batch(read_payload(env))]
            body = json.dumps({"dossiers": dossiers}).encode()
        elif method == "POST" and path == "/api/dossiers":
            payload = read_payload(env)
            dossier = create_dossier(payload)
            body = json.dumps(sync_dossier(dossier, payload["submission"].strip())).encode()
        elif method == "POST" and re.fullmatch(r"/api/dossiers/[0-9]{9}/integrations", path):
            read_payload(env)
            with closing(connect()) as db:
                row = db.execute(
                    "SELECT submission, dossier FROM links WHERE id=?", (int(path.split("/")[3]),)
                ).fetchone()
            status = 200 if row else 404
            dossier = sync_dossier(json.loads(row["dossier"]), row["submission"]) if row else {
                "error": "Dossier introuvable.",
            }
            body = json.dumps(dossier).encode()
        elif method == "GET" and re.fullmatch(r"/api/dossiers/[0-9]{9}(/reservations)?", path):
            with closing(connect()) as db:
                row = db.execute("SELECT dossier FROM links WHERE id=?", (int(path.split("/")[3]),)).fetchone()
            status = 200 if row else 404
            dossier = json.loads(row["dossier"]) if row else {"error": "Dossier introuvable."}
            body = json.dumps(dossier["reservations"] if row and path.endswith("/reservations") else dossier).encode()
        else:
            status, body = 404, b'{"error":"Ressource introuvable."}'
    except ValueError as exc:
        status, body = 400, json.dumps({"error": str(exc)}).encode()
    respond(f"{status} {HTTPStatus(status).phrase}", [
        ("Content-Type", content_type + "; charset=utf-8"), ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
    ])
    return [body]


if __name__ == "__main__":
    initialize()
    with make_server(os.getenv("PREPARATION_HOST", "127.0.0.1"), 8090, application) as server:
        server.serve_forever()
