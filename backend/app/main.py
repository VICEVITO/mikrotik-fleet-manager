import os
import re
import uuid
import datetime
import asyncio
from typing import Optional, List, Dict, Any
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Depends, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import httpx
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Boolean, desc
from sqlalchemy.orm import declarative_base, sessionmaker, Session

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:////app/data/fleet.db")
os.makedirs("/app/data", exist_ok=True)

engine = create_engine(
    DATABASE_URL, 
    connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class DBSetting(Base):
    __tablename__ = "settings"
    key = Column(String(64), primary_key=True)
    value = Column(String(256), nullable=False)

class DBDevice(Base):
    __tablename__ = "devices"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(128), index=True)
    ip = Column(String(64), unique=True, index=True, nullable=False)
    site = Column(String(128), default="N/A")
    model = Column(String(128), default="MikroTik")
    serial = Column(String(128), default="N/A")
    ros_version = Column(String(64), default="-")
    firmware = Column(String(64), default="-")
    cpu_load = Column(Integer, default=0)
    uptime = Column(String(64), default="-")
    last_seen = Column(DateTime, nullable=True)
    status = Column(String(32), default="inactif")  # actif / inactif

class DBReport(Base):
    __tablename__ = "provision_reports"
    id = Column(Integer, primary_key=True, index=True)
    device_ip = Column(String(64), index=True, nullable=False)
    action_type = Column(String(64), default="provision")
    success = Column(Boolean, default=False)
    payload_sent = Column(Text, nullable=True)
    response_output = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

Base.metadata.create_all(bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Initialisation réglage par défaut si inexistant
with SessionLocal() as db:
    inform_row = db.query(DBSetting).filter(DBSetting.key == "inform_interval").first()
    if not inform_row:
        db.add(DBSetting(key="inform_interval", value="1h"))
        db.commit()

def parse_interval_to_seconds(interval_str: str) -> int:
    val = interval_str.strip().lower()
    if val.endswith("h"):
        return int(val[:-1]) * 3600
    if val.endswith("m"):
        return int(val[:-1]) * 60
    if val.endswith("s"):
        return int(val[:-1])
    if ":" in val:
        parts = [int(p) for p in val.split(":")]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        if len(parts) == 2:
            return parts[0] * 3600 + parts[1] * 60
    try:
        return int(val)
    except ValueError:
        return 3600

# Surveillance périodique en tâche de fond (vérifie si des équipements sont devenus inactifs)
async def heartbeat_watchdog_loop():
    while True:
        try:
            await asyncio.sleep(30)
            db = SessionLocal()
            setting = db.query(DBSetting).filter(DBSetting.key == "inform_interval").first()
            interval_sec = parse_interval_to_seconds(setting.value if setting else "1h")
            # Tolérance : 1.5x l'intervalle avant de basculer en inactif (minimum 120s)
            threshold_sec = max(interval_sec * 1.5, 120)
            cutoff = datetime.datetime.utcnow() - datetime.timedelta(seconds=threshold_sec)

            devices = db.query(DBDevice).all()
            for dev in devices:
                if dev.last_seen:
                    if dev.last_seen < cutoff and dev.status != "inactif":
                        dev.status = "inactif"
                else:
                    dev.status = "inactif"
            db.commit()
            db.close()
        except Exception:
            await asyncio.sleep(10)

@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(heartbeat_watchdog_loop())
    yield
    task.cancel()

app = FastAPI(
    title="MikroTik Fleet Orchestrator",
    version="2.1.0",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

MIKROTIK_USER = os.getenv("MIKROTIK_API_USER", "admin")
MIKROTIK_PASSWORD = os.getenv("MIKROTIK_API_PASSWORD", "")
MIKROTIK_PORT = os.getenv("MIKROTIK_API_PORT", "443")
MIKROTIK_USE_HTTPS = os.getenv("MIKROTIK_USE_HTTPS", "true").lower() == "true"
MIKROTIK_SSL_VERIFY = os.getenv("MIKROTIK_SSL_VERIFY", "false").lower() == "true"
MIKROTIK_TIMEOUT = float(os.getenv("MIKROTIK_TIMEOUT_SECONDS", "8.0"))

def get_mikrotik_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        verify=MIKROTIK_SSL_VERIFY,
        timeout=httpx.Timeout(MIKROTIK_TIMEOUT),
        auth=(MIKROTIK_USER, MIKROTIK_PASSWORD)
    )

def get_base_url(ip: str) -> str:
    proto = "https" if MIKROTIK_USE_HTTPS else "http"
    return f"{proto}://{ip}:{MIKROTIK_PORT}/rest"

# Modèles Pydantic
class DeviceIngest(BaseModel):
    ip: str
    name: Optional[str] = "MikroTik-Node"
    site: Optional[str] = "N/A"
    model: Optional[str] = "MikroTik"
    serial: Optional[str] = "N/A"

class InformIntervalUpdate(BaseModel):
    interval: str = Field(..., description="Syntaxe: 1h, 30m, 2h, 01:00:00")

class HeartbeatPayload(BaseModel):
    ip: Optional[str] = None
    serial: Optional[str] = None
    ros_version: Optional[str] = None
    firmware: Optional[str] = None
    cpu_load: Optional[int] = 0
    uptime: Optional[str] = None

class ProvisionPayload(BaseModel):
    config_script: str
    action_name: Optional[str] = "bulk_provision"

class CommandExecution(BaseModel):
    command: str

@app.get("/api/health")
def health():
    return {"status": "healthy", "mode": "push_receiver_worker"}

# Gestion intervalle d'Inform
@app.get("/api/settings/inform-interval")
def get_inform_interval(db: Session = Depends(get_db)):
    setting = db.query(DBSetting).filter(DBSetting.key == "inform_interval").first()
    return {"interval": setting.value if setting else "1h"}

@app.post("/api/settings/inform-interval")
def update_inform_interval(payload: InformIntervalUpdate, db: Session = Depends(get_db)):
    raw = payload.interval.strip()
    # Validation syntaxique basique RouterOS : 1h, 30m, 45s, 01:00:00
    if not re.match(r"^(\d+[hms]|\d{1,2}:\d{2}(:\d{2})?)$", raw):
        raise HTTPException(status_code=400, detail="Format invalide. Utilisez par exemple: 1h, 30m, 45s ou 01:00:00")
    
    setting = db.query(DBSetting).filter(DBSetting.key == "inform_interval").first()
    if not setting:
        setting = DBSetting(key="inform_interval", value=raw)
        db.add(setting)
    else:
        setting.value = raw
    db.commit()
    return {"status": "updated", "interval": setting.value}

# Heartbeat / Inform endpoint appelé par les routeurs ou l'agent
@app.post("/api/heartbeat")
def receive_heartbeat(payload: HeartbeatPayload, db: Session = Depends(get_db)):
    device = None
    if payload.ip:
        device = db.query(DBDevice).filter(DBDevice.ip == payload.ip).first()
    if not device and payload.serial and payload.serial != "N/A":
        device = db.query(DBDevice).filter(DBDevice.serial == payload.serial).first()
    
    if not device:
        # Enregistrement dynamique si inconnu
        device = DBDevice(
            ip=payload.ip or "0.0.0.0",
            name=f"RTR-{payload.serial or 'DISCOVERED'}",
            serial=payload.serial or "N/A"
        )
        db.add(device)

    device.last_seen = datetime.datetime.utcnow()
    device.status = "actif"
    if payload.ros_version:
        device.ros_version = payload.ros_version
    if payload.firmware:
        device.firmware = payload.firmware
    if payload.uptime:
        device.uptime = payload.uptime
    if payload.cpu_load is not None:
        device.cpu_load = payload.cpu_load

    db.commit()
    db.refresh(device)
    return {"status": "acknowledged", "device_id": device.id, "state": device.status}

# Gestion des équipements
@app.post("/api/devices")
def register_device(payload: DeviceIngest, db: Session = Depends(get_db)):
    device = db.query(DBDevice).filter(DBDevice.ip == payload.ip).first()
    if device:
        device.name = payload.name
        device.site = payload.site
        device.model = payload.model
        device.serial = payload.serial
    else:
        device = DBDevice(
            ip=payload.ip,
            name=payload.name,
            site=payload.site,
            model=payload.model,
            serial=payload.serial,
            status="inactif"
        )
        db.add(device)
    db.commit()
    db.refresh(device)
    return {"status": "registered", "device": {"id": device.id, "ip": device.ip, "name": device.name}}

@app.get("/api/devices")
def list_devices(db: Session = Depends(get_db)):
    devices = db.query(DBDevice).order_by(DBDevice.name).all()
    out = []
    for d in devices:
        last_seen_str = d.last_seen.strftime("%d/%m/%Y %H:%M:%S") if d.last_seen else "Jamais"
        out.append({
            "id": d.id,
            "name": d.name,
            "ip": d.ip,
            "site": d.site,
            "model": d.model,
            "serial": d.serial,
            "ros_version": d.ros_version or "-",
            "firmware": d.firmware or "-",
            "uptime": d.uptime or "-",
            "cpu_load": d.cpu_load or 0,
            "status": d.status,
            "last_seen": last_seen_str
        })
    return {"count": len(out), "devices": out}

# Provisioning RouterOS
@app.post("/api/devices/{ip}/provision")
async def provision_device(ip: str, payload: ProvisionPayload, db: Session = Depends(get_db)):
    base_url = get_base_url(ip)
    script_name = f"prov_{uuid.uuid4().hex[:8]}"
    success = False
    output_log = ""

    async with get_mikrotik_client() as client:
        try:
            create_resp = await client.put(
                f"{base_url}/system/script",
                json={"name": script_name, "source": payload.config_script, "dont-require-permissions": "yes"}
            )
            if create_resp.status_code not in (200, 201):
                output_log = f"Erreur script : HTTP {create_resp.status_code} - {create_resp.text}"
            else:
                run_resp = await client.post(f"{base_url}/system/script/{script_name}/run")
                if run_resp.status_code in (200, 204):
                    success = True
                    output_log = "Configuration appliquée avec succès."
                else:
                    output_log = f"Erreur exécution : HTTP {run_resp.status_code} - {run_resp.text}"

                await client.delete(f"{base_url}/system/script/{script_name}")
        except Exception as exc:
            output_log = f"Erreur communication : {str(exc)}"

    report = DBReport(
        device_ip=ip,
        action_type=payload.action_name,
        success=success,
        payload_sent=payload.config_script,
        response_output=output_log
    )
    db.add(report)
    db.commit()
    return {"success": success, "report_id": report.id, "output": output_log}

@app.get("/api/devices/{ip}/reports")
def get_device_reports(ip: str, db: Session = Depends(get_db)):
    reports = db.query(DBReport).filter(DBReport.device_ip == ip).order_by(desc(DBReport.created_at)).limit(20).all()
    return [{
        "id": r.id,
        "action": r.action_type,
        "success": r.success,
        "payload": r.payload_sent,
        "output": r.response_output,
        "date": r.created_at.strftime("%Y-%m-%d %H:%M:%S")
    } for r in reports]

# Audit ponctuel manuel
@app.get("/api/devices/{ip}/status")
async def get_device_status(ip: str, db: Session = Depends(get_db)):
    base_url = get_base_url(ip)
    device = db.query(DBDevice).filter(DBDevice.ip == ip).first()

    async with get_mikrotik_client() as client:
        try:
            r_res = await client.get(f"{base_url}/system/resource")
            if r_res.status_code != 200:
                if device:
                    device.status = "inactif"
                    db.commit()
                return {"ip": ip, "online": False, "error": f"HTTP {r_res.status_code}"}
            res_data = r_res.json()

            r_rb = await client.get(f"{base_url}/system/routerboard")
            rb_data = r_rb.json() if r_rb.status_code == 200 else {}

            ros_ver = res_data.get("version", "-")
            cur_fw = rb_data.get("current-firmware", "-")
            up_fw = rb_data.get("upgrade-firmware", "-")
            uptime = res_data.get("uptime", "-")
            cpu = int(res_data.get("cpu-load", 0))

            if device:
                device.ros_version = ros_ver
                device.firmware = cur_fw
                device.uptime = uptime
                device.cpu_load = cpu
                device.status = "actif"
                device.last_seen = datetime.datetime.utcnow()
                db.commit()

            return {
                "ip": ip,
                "online": True,
                "ros_version": ros_ver,
                "board_name": res_data.get("board-name"),
                "cpu_load": cpu,
                "uptime": uptime,
                "current_firmware": cur_fw,
                "upgrade_firmware": up_fw
            }
        except Exception as exc:
            if device:
                device.status = "inactif"
                db.commit()
            return {"ip": ip, "online": False, "error": str(exc)}

@app.post("/api/devices/{ip}/execute")
async def execute_command(ip: str, payload: CommandExecution):
    base_url = get_base_url(ip)
    script_name = f"cli_{uuid.uuid4().hex[:8]}"
    async with get_mikrotik_client() as client:
        try:
            await client.put(f"{base_url}/system/script", json={"name": script_name, "source": payload.command})
            await client.post(f"{base_url}/system/script/{script_name}/run")
            await client.delete(f"{base_url}/system/script/{script_name}")
            return {"success": True, "output": "Commande envoyée."}
        except Exception as exc:
            return {"success": False, "error": str(exc)}


from app import archive_routes  # noqa: E402,F401
from app import lab_routes  # noqa: E402,F401
