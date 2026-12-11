"""Consultation des archives et redéploiement manuel de scripts RouterOS."""

import hmac
import os
from functools import lru_cache
from ipaddress import ip_address, ip_network
from typing import Literal, Optional

from fastapi import Depends, HTTPException, Query
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.main import DBReport, MIKROTIK_PORT, ProvisionPayload, app, get_db, provision_device


ArchiveSource = Literal["jobs", "reports"]
PAGE_SIZE = 25
site_basic = HTTPBasic(auto_error=False)


def require_site_login(credentials: Optional[HTTPBasicCredentials] = Depends(site_basic)):
    token = os.getenv("MANAGER_ARCHIVE_TOKEN", "")
    if not token:
        raise HTTPException(503, "Archives non configurées.")
    if (credentials is None or credentials.username != "upit"
            or not hmac.compare_digest(token.encode(), credentials.password.encode())):
        raise HTTPException(
            401, "Identifiants du Manager requis.",
            headers={"WWW-Authenticate": 'Basic realm="MikroTik Manager Lab"'},
        )


@lru_cache(maxsize=1)
def jobs_engine():
    url = os.getenv("MANAGER_ARCHIVE_DATABASE_URL")
    if not url:
        raise HTTPException(503, "Base des jobs non configurée.")
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 4})


def job_rows(sql, **params):
    try:
        with jobs_engine().connect() as conn:
            return conn.execute(text(sql), params).mappings().all()
    except SQLAlchemyError:
        raise HTTPException(503, "Base des jobs indisponible.") from None


@app.get("/api/archive/{source}", dependencies=[Depends(require_site_login)])
def list_archive(
    source: ArchiveSource,
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
):
    offset = (page - 1) * PAGE_SIZE
    if source == "jobs":
        rows = job_rows(
            """SELECT id, identity AS label, serial_number, status, created_at
               FROM provision_jobs
               WHERE generated_rsc IS NOT NULL AND btrim(generated_rsc) <> ''
               ORDER BY id DESC LIMIT :limit OFFSET :offset""",
            limit=PAGE_SIZE + 1,
            offset=offset,
        )
        entries = [dict(row) for row in rows]
    else:
        rows = (
            db.query(DBReport.id, DBReport.action_type, DBReport.device_ip,
                     DBReport.success, DBReport.created_at)
            .filter(DBReport.payload_sent.isnot(None), DBReport.payload_sent != "")
            .order_by(DBReport.id.desc())
            .offset(offset).limit(PAGE_SIZE + 1).all()
        )
        entries = [
            {"id": row.id, "label": row.action_type, "ip": row.device_ip,
             "status": "SUCCÈS" if row.success else "ÉCHEC", "created_at": row.created_at}
            for row in rows
        ]
    return {"items": entries[:PAGE_SIZE], "has_next": len(entries) > PAGE_SIZE,
            "api_port": str(MIKROTIK_PORT)}


def script_from_archive(source: ArchiveSource, record_id: int, db: Session):
    if source == "jobs":
        rows = job_rows(
            "SELECT generated_rsc FROM provision_jobs WHERE id = :id",
            id=record_id,
        )
        script = rows[0]["generated_rsc"] if rows else None
    else:
        row = db.query(DBReport.payload_sent).filter(DBReport.id == record_id).first()
        script = row.payload_sent if row else None
    if not script or not script.strip():
        raise HTTPException(404, "Script introuvable.")
    return script


class ArchiveDeployRequest(BaseModel):
    ip: str


def allowed_target(value: str) -> str:
    try:
        address = ip_address(value.strip())
    except ValueError:
        raise HTTPException(422, "Saisis uniquement l’adresse IPv4 du routeur.") from None
    if address.version != 4 or address.is_loopback or address.is_multicast or address.is_unspecified:
        raise HTTPException(422, "Adresse IPv4 de routeur invalide.")
    try:
        networks = [ip_network(item.strip()) for item in
                    os.getenv("MANAGER_ARCHIVE_TARGETS", "10.200.200.0/24").split(",")
                    if item.strip()]
    except ValueError:
        raise HTTPException(503, "Plages de redéploiement mal configurées.") from None
    excluded = os.getenv("MANAGER_ARCHIVE_EXCLUDED_IPS", "10.200.200.1").split(",")
    if str(address) in {item.strip() for item in excluded} or not any(
        address in network and (network.prefixlen >= 31 or
        address not in (network.network_address, network.broadcast_address))
        for network in networks
    ):
        raise HTTPException(403, "Adresse hors des plages de redéploiement du lab.")
    return str(address)


@app.post("/api/archive/{source}/{record_id}/deploy", dependencies=[Depends(require_site_login)])
async def deploy_archive(source: ArchiveSource, record_id: int,
                         payload: ArchiveDeployRequest, db: Session = Depends(get_db)):
    ip = allowed_target(payload.ip)
    if source == "jobs":
        script = await run_in_threadpool(script_from_archive, source, record_id, db)
    else:
        script = script_from_archive(source, record_id, db)
    result = await provision_device(
        ip, ProvisionPayload(config_script=script, action_name=f"archive_{source}_{record_id}"), db
    )
    return {"success": result["success"], "report_id": result["report_id"]}
