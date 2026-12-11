"use strict";

const form = document.getElementById("dossier");
const fields = form.elements;
const groups = document.getElementById("groups");
const status = document.getElementById("status");
const result = document.getElementById("result");
const inventory = {sites: [], groups: [], routers: [], access: []};
let submission;
let savedDossiers = [];

document.documentElement.classList.toggle("embedded", new URLSearchParams(location.search).has("embedded"));
document.getElementById("back").hidden = location.pathname === "/";

function node(tag, text = "") {
    const element = document.createElement(tag);
    element.textContent = text;
    return element;
}

function button(text, action) {
    const element = node("button", text);
    element.type = "button";
    element.className = "secondary";
    element.addEventListener("click", action);
    return element;
}

function label(text, field) {
    const element = node("label", text);
    element.append(field);
    return element;
}

function options(select, choices, placeholder) {
    const current = select.value;
    select.replaceChildren(new Option(placeholder, ""), ...choices.map(([value, name]) => new Option(name, value)));
    if (choices.some(([value]) => String(value) === current)) select.value = current;
}

function populatePrefixes(select, defaultPrefix) {
    for (let prefix = 1; prefix <= 32; prefix += 1) {
        const count = prefix < 31 ? 2 ** (32 - prefix) - 2 : 2 ** (32 - prefix);
        const usage = count === 1 ? " IP utilisable" : " IP utilisables";
        const detail = prefix === 31 ? " en point à point" : "";
        select.add(new Option(
            "/" + prefix + " (" + count.toLocaleString("fr-FR") + usage + detail + ")",
            prefix, false, prefix === defaultPrefix,
        ));
    }
}

async function api(path, payload) {
    const request = payload === undefined ? {} : {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload),
    };
    const response = await fetch("./api/" + path, request);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "Erreur HTTP " + response.status);
    return data;
}

function showStatus(message, error = false) {
    status.textContent = message;
    status.toggleAttribute("data-error", error);
}

async function loadInventory() {
    try {
        Object.assign(inventory, await api("inventory"));
        refresh();
    } catch (error) {
        showStatus(error.message, true);
    }
}

function resourceName(row) {
    const code = row.code || row.serial || row.id;
    return row.label ? code + " · " + row.label : code;
}

function groupRouters(card) {
    return [...card.querySelectorAll('[data-resource="routers"]')].map(select => select.value).filter(Boolean);
}

function refresh() {
    options(fields.site, inventory.sites.map(row => [row.id, row.code + " · " + row.name + " · " + row.client]),
        inventory.sites.length ? "Choisir un site" : "Créer un site dans Inventaire réseau");
    for (const kind of ["groups", "routers", "access"]) {
        const selects = [...groups.querySelectorAll('[data-resource="' + kind + '"]')];
        const selected = new Set(selects.map(select => select.value).filter(Boolean));
        const available = inventory[kind].filter(row => row.site_id == null && row.link_id == null);
        for (const select of selects) {
            const choices = available.filter(row => {
                const id = String(row.serial || row.id);
                return id === select.value || !selected.has(id);
            }).map(row => [row.serial || row.id, resourceName(row)]);
            options(select, choices, choices.length ? "Choisir…" : "Aucune ressource disponible");
        }
    }
    for (const card of groups.children) {
        const routers = groupRouters(card).map(serial => [serial, serial]);
        const vrrp = card.querySelector("[data-vrrp]").checked;
        const primary = card.querySelector("[data-primary]");
        primary.required = vrrp;
        card.querySelector("[data-vrrp-fields]").hidden = !vrrp;
        options(primary, routers, "Choisir le primaire");
        const publicPool = card.querySelector("[data-public]").checked;
        card.querySelector("[data-public-field]").hidden = !publicPool;
        card.querySelector("[data-public-prefix]").disabled = !publicPool;
        for (const select of card.querySelectorAll("[data-target]")) {
            options(select, routers, "Affecter à un routeur");
            if (routers.length === 1) select.value = routers[0][0];
        }
        for (const group of [card.querySelector("[data-routers]"), card.querySelector("[data-access]")]) {
            for (const row of group.children) row.querySelector("button").disabled = group.children.length === 1;
        }
        card.querySelector("[data-remove-group]").disabled = groups.children.length === 1;
    }
    showPreview();
}

function changeForm() {
    submission = undefined;
    refresh();
}

function addRow(card, kind) {
    const container = card.querySelector(kind === "routers" ? "[data-routers]" : "[data-access]");
    if (container.children.length >= 12) return;
    const row = node("div");
    row.className = "resource-row";
    const select = node("select");
    select.dataset.resource = kind;
    select.required = true;
    row.append(label(kind === "routers" ? "Numéro de série" : "Accès", select));
    if (kind === "access") {
        const target = node("select");
        target.dataset.target = "";
        target.required = true;
        row.append(label("Routeur", target));
    }
    row.append(button("Retirer", () => {
        if (container.children.length === 1) return;
        row.remove();
        changeForm();
    }));
    container.append(row);
    changeForm();
}

function addGroup() {
    if (groups.children.length >= 12) return;
    const card = document.getElementById("group-template").content.firstElementChild.cloneNode(true);
    populatePrefixes(card.querySelector("[data-public-prefix]"), 29);
    card.querySelector("[data-add-router]").addEventListener("click", () => addRow(card, "routers"));
    card.querySelector("[data-add-access]").addEventListener("click", () => addRow(card, "access"));
    card.querySelector("[data-remove-group]").addEventListener("click", () => {
        card.remove();
        changeForm();
    });
    groups.append(card);
    addRow(card, "routers");
    addRow(card, "access");
}

function treeItem(text, inner, level) {
    const item = node("li");
    const name = node("span", text);
    name.className = "tree-name tree-" + level;
    item.append(name);
    if (inner.length) {
        const list = node("ul");
        list.append(...inner);
        item.append(list);
    }
    return item;
}

function showPreview() {
    const site = inventory.sites.find(row => String(row.id) === fields.site.value);
    document.getElementById("client-info").textContent = site ? site.client + " · SIREN " + site.siren : "";
    let links = [...groups.children].map(card => {
        const selected = card.querySelector('[data-resource="groups"]').value;
        const row = inventory.groups.find(group => String(group.id) === selected);
        const lines = [...card.querySelectorAll("[data-access] .resource-row")].map(access => {
            const id = access.querySelector('[data-resource="access"]').value;
            const serial = access.querySelector("[data-target]").value;
            return treeItem(id || "Accès à choisir", serial ? [treeItem("#" + serial, [], "router")] : [], "access");
        });
        return treeItem(row ? resourceName(row) : "Groupe LINK à choisir", lines, "group");
    });
    const saved = site && !groups.querySelector('[data-resource="groups"]:valid')
        ? savedDossiers.filter(dossier => dossier.site.id === site.code) : [];
    if (saved.length) {
        links = saved.map(dossier => treeItem(dossier.link, dossier.access.map(
            access => treeItem(access.id, [treeItem("#" + access.reference, [], "router")], "access"),
        ), "group"));
    }
    document.getElementById("preview-note").textContent = saved.length
        ? "Groupes enregistrés pour ce dossier." : "Les identifiants sont attribués lors de la création des ressources.";
    const tree = node("ul");
    tree.className = "service-tree";
    tree.append(treeItem(site ? site.client + " · SIREN " + site.siren : "Client", [
        treeItem(site ? "UPIT-CUST-" + site.siren : "Client à choisir", [
            treeItem(site ? site.code + " · " + site.name : "Site à choisir", links, "site"),
        ], "client"),
    ], "client"));
    document.getElementById("preview").replaceChildren(tree);
}

function groupPayload(card) {
    const routers = groupRouters(card);
    return {
        id: Number(card.querySelector('[data-resource="groups"]').value),
        serials: routers,
        access: [...card.querySelectorAll("[data-access] .resource-row")].map(row => ({
            id: row.querySelector('[data-resource="access"]').value,
            router: routers.indexOf(row.querySelector("[data-target]").value),
        })),
        vrrp: card.querySelector("[data-vrrp]").checked,
        primary: routers.indexOf(card.querySelector("[data-primary]").value),
        public_prefix: card.querySelector("[data-public]").checked
            ? Number(card.querySelector("[data-public-prefix]").value) : null,
    };
}

function download(dossier, router, index) {
    const content = {client: dossier.client, site: dossier.site, link: dossier.link, ...router};
    const file = new Blob([JSON.stringify(content, null, 2)], {type: "application/json"});
    const url = URL.createObjectURL(file);
    const link = node("a");
    link.href = url;
    link.download = dossier.link + "-routeur-" + (index + 1) + ".json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function dossierView(dossier) {
    const section = node("section");
    const reservations = node("ul");
    const kinds = {public: "Pool public", supervision: "Supervision", vrrp: "VRRP"};
    for (const request of dossier.reservations) {
        const detail = request.network || request.error || "En attente de NetBox";
        reservations.append(node("li", kinds[request.type] + " /" + request.prefix + " · " + detail));
    }
    const generation = dossier.generation || {};
    const message = generation.status === "submitted"
        ? "Dossier transmis au générateur" + (generation.job_id == null ? "." : " · Demande " + generation.job_id)
        : generation.error || "En attente du générateur.";
    const actions = node("div");
    actions.className = "actions";
    dossier.routers.forEach((router, index) => {
        const role = {primary: " · Primaire", backup: " · Secours"}[router.vrrp_role] || "";
        actions.append(button("Dossier " + router.serial + role, () => download(dossier, router, index)));
    });
    if (generation.status !== "submitted" && generation.status !== "uncertain") {
        const retry = button("Relancer les intégrations", async () => {
            retry.disabled = true;
            try {
                const updated = await api("dossiers/" + dossier.link.split("-").pop() + "/integrations", {});
                section.replaceWith(dossierView(updated));
            } catch (error) {
                showStatus(error.message, true);
            } finally {
                retry.disabled = false;
            }
        });
        actions.append(retry);
    }
    section.append(node("h2", dossier.link), reservations, node("p", message), actions);
    return section;
}

form.addEventListener("change", changeForm);
form.addEventListener("input", () => { submission = undefined; });
document.getElementById("add-group").addEventListener("click", addGroup);
window.addEventListener("message", event => {
    if (event.origin === location.origin && event.source === window.parent && event.data === "preparation-refresh") {
        loadInventory();
    }
});
window.addEventListener("focus", loadInventory);

form.addEventListener("submit", async event => {
    event.preventDefault();
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    showStatus("Enregistrement…");
    try {
        submission ??= crypto.randomUUID();
        const response = await api("batches", {
            submission, site_id: Number(fields.site.value),
            groups: [...groups.children].map(groupPayload),
            lan: fields.lan.value, range_start: fields.range_start.value, range_end: fields.range_end.value,
            supervision_prefix: Number(fields.supervision_prefix.value),
        });
        savedDossiers = response.dossiers;
        result.replaceChildren(...response.dossiers.map(dossierView));
        result.hidden = false;
        groups.replaceChildren();
        addGroup();
        showStatus(response.dossiers.length + " groupe(s) enregistré(s).");
        await loadInventory();
    } catch (error) {
        showStatus(error.message, true);
    } finally {
        submit.disabled = false;
    }
});

populatePrefixes(fields.supervision_prefix, 30);
addGroup();
loadInventory();
