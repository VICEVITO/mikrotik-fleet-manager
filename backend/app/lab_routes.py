"""Console RouterOS et topologie du lab MikroTik."""

import asyncio
import os
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.archive_routes import require_site_login
from app.main import (
    DBDevice, MIKROTIK_PORT, ProvisionPayload, app, get_base_url, get_db,
    get_mikrotik_client, provision_device,
)


def managed_ranges():
    raw = os.getenv("MANAGER_CONSOLE_TARGETS", "10.200.200.0/24,10.100.100.0/24")
    try:
        return tuple(ip_network(value.strip()) for value in raw.split(",") if value.strip())
    except ValueError:
        raise HTTPException(503, "Plages des routeurs du lab mal configurées.") from None


def canonical_ipv4(value):
    try:
        address = ip_address(str(value).strip())
    except ValueError:
        return None
    return address if address.version == 4 else None


def target_allowed(address, ranges):
    if not address or address.is_loopback or address.is_unspecified or address.is_multicast:
        return False
    excluded = {"10.200.200.1", "10.100.100.1", "10.69.150.11", "10.69.150.12"}
    return str(address) not in excluded and any(
        address in subnet and (subnet.prefixlen >= 31 or
        address not in (subnet.network_address, subnet.broadcast_address))
        for subnet in ranges
    )


def require_target(value):
    address = canonical_ipv4(value)
    if address is None:
        raise HTTPException(422, "Saisis une IPv4 seule, sans port.")
    if not target_allowed(address, managed_ranges()):
        raise HTTPException(403, "Adresse hors des plages de gestion du lab.")
    return str(address)


def same_site_write(request: Request):
    origin = request.headers.get("origin")
    if origin:
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or parsed.netloc.lower() != request.headers.get("host", "").lower():
            raise HTTPException(403, "Origine de connexion inattendue.")
    if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
        raise HTTPException(403, "La commande doit partir du Manager.")


class ConsoleCommand(BaseModel):
    ip: str = Field(max_length=45)
    command: str = Field(min_length=1, max_length=16384)


class ConsoleScript(BaseModel):
    ip: str = Field(max_length=45)
    script: str = Field(min_length=1, max_length=262144)


@app.get("/api/lab-console/targets", dependencies=[Depends(require_site_login)])
def list_targets(db: Session = Depends(get_db)):
    ranges = managed_ranges()
    rows = db.query(DBDevice.name, DBDevice.ip).order_by(DBDevice.name).all()
    return {
        "devices": [{"name": row.name, "ip": row.ip,
                     "allowed": target_allowed(canonical_ipv4(row.ip), ranges)} for row in rows],
        "api_port": str(MIKROTIK_PORT),
        "managed_ranges": [str(network) for network in ranges],
    }


class ManualDevice(BaseModel):
    ip: str = Field(max_length=45)
    name: str = Field(min_length=1, max_length=128)
    site: str = Field(default="Lab", max_length=128)
    serial: str = Field(default="", max_length=128)


@app.post("/api/lab-console/inventory", status_code=201,
          dependencies=[Depends(require_site_login), Depends(same_site_write)])
def add_inventory_device(payload: ManualDevice, db: Session = Depends(get_db)):
    ip = require_target(payload.ip)
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, "Renseigne le nom du routeur.")
    if db.query(DBDevice.id).filter(DBDevice.ip == ip).first():
        raise HTTPException(409, "Cette IP est déjà enregistrée dans le Parc.")
    serial = payload.serial.strip().upper() or "N/A"
    if serial != "N/A" and db.query(DBDevice.id).filter(func.upper(DBDevice.serial) == serial).first():
        raise HTTPException(409, "Ce numéro de série est déjà enregistré dans le Parc.")
    device = DBDevice(
        name=name, ip=ip, site=payload.site.strip() or "Lab", serial=serial, status="inactif",
    )
    db.add(device)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Cette IP est déjà enregistrée dans le Parc.") from None
    return {"ip": ip, "name": name}


@app.post("/api/lab-console/execute",
          dependencies=[Depends(require_site_login), Depends(same_site_write)])
async def execute_lab_command(payload: ConsoleCommand):
    ip = require_target(payload.ip)
    if not payload.command.strip():
        raise HTTPException(422, "La commande est vide.")
    try:
        async with get_mikrotik_client() as client:
            response = await client.post(
                f"{get_base_url(ip)}/execute",
                json={"script": payload.command, "as-string": ""},
                timeout=httpx.Timeout(65, connect=5),
            )
    except httpx.RequestError:
        raise HTTPException(502, "Le routeur ne répond pas sur son port REST.") from None
    try:
        result = response.json()
    except ValueError:
        result = None
    if not response.is_success:
        detail = result.get("detail", "") if isinstance(result, dict) else ""
        raise HTTPException(502, f"RouterOS a refusé la commande (HTTP {response.status_code}). {detail}")
    if isinstance(result, dict):
        return {"ip": ip, "output": result.get("ret", "")}
    if result in ([], None):
        return {"ip": ip, "output": ""}
    return {"ip": ip, "output": result}


@app.post("/api/lab-console/provision",
          dependencies=[Depends(require_site_login), Depends(same_site_write)])
async def apply_lab_script(payload: ConsoleScript, db: Session = Depends(get_db)):
    ip = require_target(payload.ip)
    if not payload.script.strip():
        raise HTTPException(422, "Le script est vide.")
    result = await provision_device(
        ip, ProvisionPayload(config_script=payload.script, action_name="script_manuel"), db
    )
    return {"ip": ip, **result}


async def chr_table(client, base_url, path, properties, auth):
    kwargs = {"auth": auth} if auth is not None else {}
    try:
        response = await client.get(
            base_url + path, params={".proplist": properties},
            timeout=httpx.Timeout(5, connect=3), **kwargs,
        )
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            return [], "Format REST inattendu."
        return rows, None
    except httpx.HTTPStatusError as exc:
        return [], f"Le CHR a répondu HTTP {exc.response.status_code}."
    except (httpx.RequestError, ValueError):
        return [], "API REST du CHR injoignable ou réponse invalide."


def collect_links(sessions, neighbours, inventory):
    by_ip = {row["ip"]: row for row in inventory}
    links = {"ftth": [], "ftto": []}
    for collection, entries, address_key, condition in (
        ("ftth", sessions, "address", lambda row: row.get("service") == "pppoe"),
        ("ftto", neighbours, "address", lambda row: "ftto" in str(row.get("interface", "")).lower()
         and row.get("invalid") not in (True, "true") and bool(row.get("mac-address"))),
    ):
        seen = set()
        for row in entries:
            address = canonical_ipv4(row.get(address_key))
            if not address or not condition(row) or str(address) in seen:
                continue
            ip = str(address)
            seen.add(ip)
            known = by_ip.get(ip, {})
            links[collection].append({
                "ip": ip, "name": known.get("name") or row.get("name") or ip,
                "source": "PPPoE actif" if collection == "ftth" else "Voisin ARP FTTO",
                "interface": row.get("interface"), "uptime": row.get("uptime"),
                "mac": row.get("caller-id") or row.get("mac-address"),
            })
    attached = {link["ip"] for group in links.values() for link in group}
    return {**links, "unconfirmed": [row for row in inventory if row["ip"] not in attached]}


@app.get("/api/lab-console/topology", dependencies=[Depends(require_site_login)])
async def read_topology(db: Session = Depends(get_db)):
    inventory = [{"name": row.name, "ip": row.ip, "status": row.status}
                 for row in db.query(DBDevice.name, DBDevice.ip, DBDevice.status).order_by(DBDevice.name)]
    chr_ip = str(canonical_ipv4(os.getenv("MANAGER_CHR_IPV4", "10.69.150.12")) or "10.69.150.12")
    base_url = get_base_url(chr_ip)
    chr_user = os.getenv("MANAGER_CHR_API_USER")
    chr_password = os.getenv("MANAGER_CHR_API_PASSWORD")
    auth = (chr_user, chr_password) if chr_user and chr_password else None
    async with get_mikrotik_client() as client:
        (sessions, ftth_error), (neighbours, ftto_error) = await asyncio.gather(
            chr_table(client, base_url, "/ppp/active", "name,service,address,caller-id,uptime", auth),
            chr_table(client, base_url, "/ip/arp", "address,interface,mac-address,invalid", auth),
        )
    return {
        "server": {"ip": "10.69.150.11", "network": "10.69.150.0/24", "bridge": "vmbr0"},
        "chr": {"ip": chr_ip},
        "sources": {"ftth": ftth_error, "ftto": ftto_error},
        **collect_links(sessions, neighbours, inventory),
    }
