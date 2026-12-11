"""Calls to NetBox and the configuration rendering endpoint."""

import json
import os
from ipaddress import ip_network
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class IntegrationError(Exception):
    def __init__(self, message, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


HTTP = build_opener(NoRedirect())
PARENT_VARS = {
    "public": "NETBOX_PUBLIC_PARENT_ID",
    "supervision": "NETBOX_SUPERVISION_PARENT_ID",
    "vrrp": "NETBOX_VRRP_PARENT_ID",
}


def json_request(service, url, authorization, payload=None, key=None):
    try:
        target = urlsplit(url)
        valid = target.scheme in {"https", "http"} and bool(target.hostname) and target.username is None
    except ValueError:
        valid = False
    if not valid:
        raise IntegrationError(f"{service} : URL invalide.")
    headers = {"Accept": "application/json", "Authorization": authorization}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    if key:
        headers["Idempotency-Key"] = key
    try:
        with HTTP.open(Request(url, data=body, headers=headers), timeout=8) as response:
            data = response.read(1048577)
            if len(data) > 1048576:
                raise IntegrationError(f"{service} : réponse trop volumineuse.", uncertain=body is not None)
            return json.loads(data)
    except HTTPError as exc:
        exc.close()
        raise IntegrationError(
            f"{service} : HTTP {exc.code}.",
            uncertain=body is not None and (exc.code >= 500 or exc.code == 408),
        ) from None
    except (URLError, OSError, ValueError):
        raise IntegrationError(
            f"{service} : connexion interrompue ou réponse invalide.",
            uncertain=body is not None,
        ) from None


def reserve_prefix(dossier, reservation, submission, save):
    kind = reservation["type"]
    token = os.getenv("NETBOX_TOKEN", "").strip()
    url = os.getenv("NETBOX_URL", "").strip().rstrip("/")
    parent = os.getenv(PARENT_VARS[kind], "").strip()
    if not (token and url and parent):
        return
    if not parent.isascii() or not parent.isdigit() or int(parent) <= 0:
        reservation.update(error=f"{PARENT_VARS[kind]} doit contenir l’identifiant numérique du préfixe parent.")
        return
    prefixes = url.removesuffix("/api") + "/api/ipam/prefixes/"
    authorization = ("Bearer " if token.startswith("nbt_") else "Token ") + token
    reference = dossier["link"] + " " + kind + " " + submission
    query = urlencode({"description": reference})
    posting = False
    try:
        result = json_request("NetBox", prefixes + "?" + query, authorization)
        if not isinstance(result, dict) or not isinstance(result.get("results"), list):
            raise IntegrationError("NetBox : réponse de recherche inattendue.")
        matches = [row for row in result["results"] if row.get("description") == reference]
        if result.get("next") or len(matches) > 1:
            raise IntegrationError("NetBox : résultat de recherche ambigu pour cette réservation.")
        if matches:
            record = matches[0]
        elif reservation["status"] == "uncertain":
            reservation.update(error="NetBox : aucune réservation retrouvée. Vérifie le préfixe dans NetBox avant toute nouvelle demande.")
            return
        else:
            reservation.update(status="uncertain")
            save()
            posting = True
            record = json_request("NetBox", f"{prefixes}{parent}/available-prefixes/", authorization, {
                "prefix_length": reservation["prefix"], "status": "reserved", "description": reference,
            })
        if isinstance(record, list) and len(record) == 1:
            record = record[0]
        try:
            network = ip_network(record["prefix"])
            if network.version != 4 or network.prefixlen != reservation["prefix"] or type(record["id"]) is not int:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise IntegrationError("NetBox : préfixe ou identifiant inattendu.", uncertain=True) from None
    except IntegrationError as exc:
        if exc.uncertain:
            reservation["status"] = "uncertain"
        elif posting:
            reservation["status"] = "pending"
        reservation["error"] = str(exc)
        return
    reservation.update(status="reserved", network=str(network), netbox_id=record["id"])
    reservation.pop("error", None)


def send_to_generator(dossier, submission, save):
    url = os.getenv("PROVISIONING_GENERATE_URL", "").strip()
    token = os.getenv("PROVISIONING_TOKEN", "").strip()
    if not url or not token or any(item["status"] != "reserved" for item in dossier["reservations"]):
        return
    generation = dossier.setdefault("generation", {"status": "pending"})
    if generation["status"] != "pending":
        return
    try:
        path = urlsplit(url).path.rstrip("/")
    except ValueError:
        generation["error"] = "URL du générateur invalide."
        return
    if path.endswith("/provision"):
        generation["error"] = "Indique un endpoint de génération seule. /provision programme aussi un déploiement."
        return
    payload = {key: value for key, value in dossier.items() if key != "generation"}
    generation.update(status="uncertain", error="Vérifie le résultat chez le générateur avant de renvoyer le dossier.")
    save()
    try:
        result = json_request("Générateur", url, "Bearer " + token, payload, key=submission)
    except IntegrationError as exc:
        generation.update(status="uncertain" if exc.uncertain else "pending", error=str(exc))
        return
    generation.update(status="submitted")
    generation.pop("error", None)
    if isinstance(result, dict) and isinstance(result.get("job_id"), (str, int)):
        generation["job_id"] = result["job_id"]
