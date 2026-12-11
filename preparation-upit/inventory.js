"use strict";

const form = document.getElementById("inventory-form");
const fields = form.elements;
const status = document.getElementById("status");
const listing = document.getElementById("inventory-list");
const search = document.getElementById("inventory-search");
const catalog = document.getElementById("inventory-catalog");
const sections = {site: ["sites", "Sites"], group: ["groups", "Groupes de liens"],
    access: ["access", "Accès Internet"], router: ["routers", "Routeurs"]};
let stock = {sites: [], groups: [], access: [], routers: []};

document.documentElement.classList.toggle("embedded", new URLSearchParams(location.search).has("embedded"));

function showStatus(message, error = false) {
    status.textContent = message;
    status.toggleAttribute("data-error", error);
}

function render() {
    const [key, title] = sections[fields.resource.value];
    document.getElementById("inventory-heading").textContent = title;
    const clients = [...new Set(stock.sites.map(row => row.client))];
    document.getElementById("known-clients").replaceChildren(...clients.map(client => new Option(client)));
    listing.replaceChildren(...stock[key].map(row => resourceItem(key, row)));
    if (!listing.children.length) {
        const empty = document.createElement("li");
        empty.textContent = "Aucune ressource enregistrée.";
        listing.append(empty);
    }
}

function resourceItem(kind, row, location = "") {
    const item = document.createElement("li");
    const name = document.createElement("strong");
    name.textContent = row.code || row.serial || row.id;
    const detail = document.createElement("span");
    detail.textContent = kind === "sites"
        ? [row.name, row.client, "SIREN " + row.siren].join(" · ")
        : [row.label, row.link_id != null || row.site_id != null ? "Affecté" : "Disponible", location]
            .filter(Boolean).join(" · ");
    item.append(name, detail);
    return item;
}

function normalize(value) {
    return value.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();
}

function renderCatalog() {
    const words = normalize(search.value).trim().split(/\s+/).filter(Boolean);
    const sites = new Map(stock.sites.map(row => [row.id, row]));
    const groups = new Map(stock.groups.map(row => [row.id, row]));
    const panels = [];
    let count = 0;
    for (const [kind, title] of Object.values(sections)) {
        const list = document.createElement("ul");
        list.className = "inventory-list";
        for (const row of stock[kind]) {
            const assignedGroup = groups.get(row.link_id);
            const assignedSite = sites.get(row.site_id ?? assignedGroup?.site_id);
            const location = [assignedGroup?.code, assignedSite?.code, assignedSite?.name, assignedSite?.client,
                assignedSite?.siren].filter(Boolean).join(" · ");
            const item = resourceItem(kind, row, location);
            const terms = normalize(title + " " + [...item.children].map(element => element.textContent).join(" "));
            if (words.every(word => terms.includes(word))) {
                list.append(item);
                count += 1;
            }
        }
        if (list.children.length) {
            const panel = document.createElement("div");
            panel.className = "inventory-category";
            const heading = document.createElement("h3");
            heading.textContent = title;
            panel.append(heading, list);
            panels.push(panel);
        }
    }
    catalog.replaceChildren(...panels);
    document.getElementById("inventory-count").textContent = count
        ? count + (count === 1 ? " ressource" : " ressources")
        : words.length ? "Aucune ressource trouvée." : "Aucune ressource enregistrée.";
}

function switchResource() {
    for (const label of form.querySelectorAll("[data-fields]")) {
        label.hidden = !label.dataset.fields.split(" ").includes(fields.resource.value);
        label.querySelector("input, select").disabled = label.hidden;
    }
    render();
}

async function load() {
    try {
        const response = await fetch("../api/inventory");
        if (!response.ok) throw new Error("Impossible de charger l’inventaire.");
        stock = await response.json();
        render();
        renderCatalog();
    } catch (error) {
        showStatus(error.message, true);
    }
}

fields.resource.addEventListener("change", switchResource);
search.addEventListener("input", renderCatalog);
fields.client.addEventListener("change", () => {
    const matches = new Set(stock.sites.filter(row => row.client === fields.client.value).map(row => row.siren));
    if (matches.size === 1) fields.siren.value = [...matches][0];
});
form.addEventListener("submit", async event => {
    event.preventDefault();
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    try {
        const response = await fetch("../api/inventory", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(Object.fromEntries(new FormData(form))),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Enregistrement impossible.");
        showStatus(result.id + " enregistré.");
        for (const name of ["site", "serial", "label"]) fields[name].value = "";
        await load();
    } catch (error) {
        showStatus(error.message, true);
    } finally {
        submit.disabled = false;
    }
});
window.addEventListener("message", event => {
    if (event.origin === location.origin && event.source === window.parent && event.data === "preparation-refresh") {
        load();
    }
});
switchResource();
load();
