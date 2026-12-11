(() => {
    const byId = (id) => document.getElementById(id);
    const dashboard = document.querySelector("body > main");
    const layout = byId("lab-layout");
    if (!dashboard || !layout) return;
    dashboard.before(layout);
    const toggle = byId("lab-sidebar-toggle");
    const header = document.querySelector("body > header");
    const headerRow = header?.firstElementChild;
    if (headerRow?.children.length >= 2) {
        header.classList.add("lab-site-header");
        headerRow.classList.add("lab-header-inner");
        headerRow.children[0].classList.add("lab-header-brand");
        headerRow.children[1].classList.add("lab-header-controls");
        const sidebarHeader = document.createElement("div");
        sidebarHeader.className = "lab-sidebar-header";
        const brandLink = headerRow.children[0].querySelector(":scope > a");
        const oldLogo = brandLink?.firstElementChild;
        if (oldLogo && brandLink.children.length >= 3) {
            const logo = document.createElement("img");
            logo.className = "lab-sidebar-logo";
            logo.alt = "UP IT";
            logo.src = document.querySelector('link[rel~="icon"][href]')?.href ?? "/favicon.ico";
            sidebarHeader.append(logo);
            brandLink.children[1].remove();
            oldLogo.remove();
        }
        sidebarHeader.append(toggle);
        header.prepend(sidebarHeader);
    }

    toggle.addEventListener("click", () => {
        const open = layout.dataset.sidebar === "closed";
        layout.dataset.sidebar = open ? "open" : "closed";
        const label = open ? "Fermer le menu" : "Ouvrir le menu";
        toggle.setAttribute("aria-expanded", String(open));
        toggle.setAttribute("aria-label", label);
        toggle.title = label;
    });
    const content = byId("lab-content");
    content.prepend(dashboard);
    const views = { parc: dashboard, cli: byId("lab-cli"), scripts: byId("lab-scripts"),
        architecture: byId("lab-architecture"), preparation: byId("lab-preparation"), resources: byId("lab-resources") };
    const managedFrames = {preparation: byId("lab-preparation-frame"), resources: byId("lab-resources-frame")};
    for (const frame of Object.values(managedFrames)) {
        let resize;
        frame?.addEventListener("load", () => {
            resize?.disconnect();
            const page = frame.contentDocument?.body;
            if (!page) return;
            resize = new ResizeObserver(() => {
                frame.style.height = Math.ceil(page.getBoundingClientRect().height) + "px";
            });
            resize.observe(page);
        });
    }
    const navigation = [...layout.querySelectorAll("[data-lab-view]")];
    const navigationIcons = {
        parc: '<rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01M7 17h.01M12 7h5m-5 10h5"/>',
        cli: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>',
        scripts: '<path d="M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6"/>',
        architecture: '<rect x="9" y="3" width="6" height="5" rx="1"/><rect x="3" y="16" width="6" height="5" rx="1"/><rect x="15" y="16" width="6" height="5" rx="1"/><path d="M12 8v4m-6 4v-4h12v4"/>',
        preparation: '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V3h6v1M9 10h6m-6 4h6m-6 4h4"/>',
        resources: '<rect x="4" y="4" width="16" height="5" rx="1"/><rect x="4" y="10" width="16" height="10" rx="1"/><path d="M10 14h4"/>',
    };
    for (const button of navigation) {
        const label = document.createElement("span");
        label.className = "lab-nav-label";
        label.textContent = button.textContent.trim();
        button.title = label.textContent;
        button.setAttribute("aria-label", label.textContent);
        const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        icon.setAttribute("viewBox", "0 0 24 24");
        icon.setAttribute("aria-hidden", "true");
        icon.innerHTML = navigationIcons[button.dataset.labView];
        button.replaceChildren(icon, label);
    }
    const forms = [...layout.querySelectorAll("[data-lab-form]")];
    const topologyStatus = byId("lab-topology-status");
    const map = byId("lab-map");
    let activeNode = null;
    let zoom = 100;
    let inFlightTopology = false;

    async function api(endpoint, payload) {
        const options = { cache: "no-store", credentials: "same-origin" };
        if (payload) Object.assign(options, {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        const response = await fetch("/api/lab-console/" + endpoint, options);
        const data = (response.headers.get("content-type") || "").includes("application/json")
            ? await response.json() : {};
        if (!response.ok) {
            throw new Error(typeof data.detail === "string" ? data.detail
                : response.status === 401 ? "Recharge la page et connecte-toi au Manager."
                : "Le Manager a répondu HTTP " + response.status + ".");
        }
        return data;
    }

    const inventoryDialog = byId("lab-inventory-dialog");
    const inventoryForm = byId("lab-inventory-form");
    const inventoryStatus = byId("lab-inventory-status");
    const inventoryNote = document.createElement("p");
    inventoryNote.className = "lab-parc-notice";
    inventoryNote.setAttribute("role", "status");
    const addDevice = document.createElement("button");
    addDevice.type = "button";
    addDevice.className = "lab-primary";
    addDevice.textContent = "Ajouter un routeur";
    addDevice.setAttribute("aria-haspopup", "dialog");
    const generator = dashboard.querySelector('button[onclick="openScriptGenerator()"]');
    const actions = document.createElement("div");
    actions.className = "lab-parc-actions";
    if (generator) {
        const card = generator.parentElement.parentElement;
        generator.before(actions);
        actions.append(generator, addDevice);
        card.before(inventoryNote);
    } else {
        actions.append(addDevice);
        dashboard.prepend(actions, inventoryNote);
    }

    addDevice.addEventListener("click", () => {
        inventoryStatus.textContent = "";
        inventoryDialog.showModal();
    });
    inventoryForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        const submit = inventoryForm.querySelector('button[type="submit"]');
        if (submit.disabled) return;
        submit.disabled = true;
        inventoryStatus.textContent = "";
        try {
            const fields = Object.fromEntries(new FormData(inventoryForm).entries());
            const device = await api("inventory", fields);
            inventoryNote.textContent = device.name + " (" + device.ip + ") a été ajouté au Parc.";
            inventoryForm.reset();
            inventoryDialog.close();
            if (typeof fetchDevices === "function") await fetchDevices();
        } catch (error) {
            inventoryStatus.textContent = error.message;
        } finally {
            submit.disabled = false;
        }
    });

    function showView(name) {
        for (const [view, element] of Object.entries(views)) {
            if (element) element.hidden = view !== name;
        }
        for (const button of navigation) {
            if (button.dataset.labView === name) button.setAttribute("aria-current", "page");
            else button.removeAttribute("aria-current");
        }
        if (name === "cli" || name === "scripts") refreshTargets(views[name].querySelector("form"));
        if (name === "architecture") refreshTopology();
        const frame = managedFrames[name];
        if (frame) {
            if (!frame.hasAttribute("src")) frame.src = frame.dataset.src;
            else frame.contentWindow.postMessage("preparation-refresh", location.origin);
        }
    }

    async function refreshTargets(form) {
        const devices = form.elements.namedItem("device");
        const port = form.querySelector("[data-lab-port]");
        try {
            const data = await api("targets");
            const previous = devices.value;
            devices.replaceChildren(new Option("Choisir un routeur", ""));
            for (const device of data.devices) {
                const label = device.name + " · " + device.ip + (device.allowed ? "" : " (hors lab)");
                const option = new Option(label, device.ip);
                option.disabled = !device.allowed;
                devices.add(option);
            }
            if (previous && [...devices.options].some((option) => option.value === previous && !option.disabled)) {
                devices.value = previous;
            }
            port.value = data.api_port;
        } catch (error) {
            form.querySelector("[data-lab-status]").textContent = error.message;
        }
    }

    for (const form of forms) {
        form.querySelector("[data-lab-target]").append(byId("lab-target-template").content.cloneNode(true));
        const selector = form.elements.namedItem("device");
        const manual = form.elements.namedItem("ip");
        const output = form.querySelector("[data-lab-output]");
        const status = form.querySelector("[data-lab-status]");
        const endpoint = form.dataset.labForm;
        const payloadKey = endpoint === "execute" ? "command" : "script";
        const field = form.elements.namedItem(payloadKey);
        const send = form.querySelector('button[type="submit"]');
        selector.addEventListener("change", () => { if (selector.value) manual.value = ""; });
        manual.addEventListener("input", () => { if (manual.value.trim()) selector.value = ""; });
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (send.disabled) return;
            const ip = manual.value.trim() || selector.value;
            if (!ip || !field.value.trim()) {
                status.textContent = ip ? "Saisis le contenu à envoyer." : "Choisis un routeur ou saisis son IP.";
                return;
            }
            send.disabled = true;
            output.hidden = true;
            status.textContent = "Envoi vers " + ip + "…";
            try {
                const result = await api(endpoint, { ip, [payloadKey]: field.value });
                status.textContent = endpoint === "execute" ? "Réponse de " + result.ip
                    : (result.success ? "Script appliqué" : "Échec du script") + " sur " + result.ip
                    + " · Rapport #" + result.report_id;
                output.textContent = typeof result.output === "string"
                    ? result.output || "Aucune sortie." : JSON.stringify(result.output, null, 2);
                output.hidden = false;
            } catch (error) {
                status.textContent = error.message;
            } finally {
                send.disabled = false;
            }
        });
        form.querySelector("[data-lab-copy]")?.addEventListener("click", async () => {
            if (!field.value) return;
            try {
                await navigator.clipboard.writeText(field.value);
                status.textContent = "Script copié.";
            } catch {
                field.focus();
                field.select();
                status.textContent = "Le script est sélectionné. Copie-le avec Ctrl+C.";
            }
        });
    }

    function make(tag, label, className) {
        const element = document.createElement(tag);
        if (label) element.textContent = label;
        if (className) element.className = className;
        return element;
    }

    function selectNode(node, button) {
        map.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
        button.setAttribute("aria-pressed", "true");
        activeNode = node;
        const details = byId("lab-node-details");
        details.replaceChildren(
            make("dt", "Équipement"), make("dd", node.name),
            ...Object.entries(node.details).filter(([, value]) => value).flatMap(
                ([label, value]) => [make("dt", label), make("dd", value)]
            ),
        );
        byId("lab-node-actions").hidden = !node.manage;
    }

    function mapNode(node) {
        const button = make("button", "", "lab-node");
        button.type = "button";
        button.dataset.kind = node.kind;
        button.dataset.nodeId = node.id;
        button.setAttribute("aria-pressed", "false");
        const icon = make("span", "", "lab-node-icon");
        icon.setAttribute("aria-hidden", "true");
        const text = make("span", "", "lab-node-label");
        text.append(make("strong", node.name), make("small", node.caption));
        button.append(icon, text);
        button.addEventListener("click", () => selectNode(node, button));
        return button;
    }

    function renderTopology(data) {
        const previousNodeId = activeNode?.id || "chr";
        const spine = [
            { id: "server", kind: "server", name: "Serveur Debian", caption: data.server.ip,
                details: { "Adresse IP": data.server.ip } },
            { id: "bridge", kind: "bridge", name: data.server.bridge, caption: data.server.network,
                details: { "Réseau": data.server.network } },
            { id: "chr", kind: "router", name: "MikroTik CHR", caption: data.chr.ip,
                details: { "Adresse IP": data.chr.ip, "Administration": "ether1" } },
        ];
        map.replaceChildren();
        let selected = null;
        function registerNode(node) {
            const button = mapNode(node);
            if (node.id === previousNodeId || (!selected && node.id === "chr")) {
                selected = { node, button };
            }
            return button;
        }
        for (const node of spine) map.append(registerNode(node), make("div", "", "lab-wire"));
        const branches = make("div", "", "lab-leaves");
        for (const [key, title, port, method] of [
            ["ftth", "FTTH", "ether3", "Sessions PPPoE"],
            ["ftto", "FTTO", "ether2", "Voisins ARP"],
        ]) {
            const branch = make("section", "", "lab-branch");
            branch.dataset.branch = key;
            branch.setAttribute("aria-label", "Collecte " + title);
            const devices = data[key];
            const error = data.sources[key];
            const count = devices.length + (devices.length === 1 ? " équipement" : " équipements");
            branch.append(registerNode({
                id: key, kind: key, name: "Collecte " + title, caption: port + " · " + method,
                details: { "Interface CHR": port, "Découverte": method, "Équipements détectés": count,
                    "État de la lecture": error || "Opérationnelle" },
            }));
            const items = make("ul", "", "lab-endpoints");
            if (error || !devices.length) {
                items.classList.add("lab-endpoints-empty");
                items.append(make("li", error || "Aucun équipement détecté."));
            }
            for (const device of data[key]) {
                const item = make("li");
                item.append(registerNode({
                    id: key + ":" + device.ip, kind: "cpe", name: device.name,
                    caption: device.ip, manage: true, ip: device.ip,
                    details: { "Adresse IP": device.ip, "Source": device.source,
                        "Interface": device.interface, "Adresse MAC": device.mac, "Durée": device.uptime },
                }));
                items.append(item);
            }
            branch.append(items);
            branches.append(branch);
        }
        map.append(branches);
        if (selected) selectNode(selected.node, selected.button);
        const unconfirmed = byId("lab-unconfirmed");
        unconfirmed.replaceChildren();
        for (const device of data.unconfirmed) {
            unconfirmed.append(make("li", device.name + " · " + device.ip));
        }
        if (!data.unconfirmed.length) unconfirmed.append(make("li", "Aucun."));
    }

    async function refreshTopology() {
        if (inFlightTopology) return;
        inFlightTopology = true;
        byId("lab-refresh").disabled = true;
        topologyStatus.textContent = "Lecture du CHR…";
        try {
            const data = await api("topology");
            renderTopology(data);
            topologyStatus.textContent = data.sources.ftth || data.sources.ftto
                ? "Lecture du CHR partielle ou indisponible."
                : "Données du CHR actualisées.";
        } catch (error) {
            topologyStatus.textContent = error.message;
        } finally {
            inFlightTopology = false;
            byId("lab-refresh").disabled = false;
        }
    }

    function openNodeView(name) {
        if (!activeNode?.manage) return;
        const form = views[name].querySelector("form");
        form.elements.namedItem("device").value = "";
        form.elements.namedItem("ip").value = activeNode.ip;
        showView(name);
    }

    function setZoom(value) {
        zoom = Math.max(65, Math.min(150, value));
        map.style.setProperty("--lab-zoom", zoom / 100);
        byId("lab-zoom-reset").textContent = zoom + " %";
    }

    byId("lab-node-cli").addEventListener("click", () => openNodeView("cli"));
    byId("lab-node-script").addEventListener("click", () => openNodeView("scripts"));
    byId("lab-refresh").addEventListener("click", refreshTopology);
    byId("lab-zoom-out").addEventListener("click", () => setZoom(zoom - 15));
    byId("lab-zoom-in").addEventListener("click", () => setZoom(zoom + 15));
    byId("lab-zoom-reset").addEventListener("click", () => setZoom(100));
    for (const button of navigation) button.addEventListener("click", () => showView(button.dataset.labView));
})();
