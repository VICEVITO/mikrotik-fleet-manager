(() => {
    const element = (id) => document.getElementById(id);
    const panel = element("archive-panel");
    const source = element("archive-source");
    const prev = element("archive-prev");
    const next = element("archive-next");
    const push = element("archive-push");
    const router = element("archive-device");
    const manualIp = element("archive-ip");
    const feedback = element("archive-feedback");
    let page = 1;
    let selected = null;
    let busy = false;
    let listVersion = 0;

    function cell(row, value) {
        const node = row.insertCell();
        node.className = "border-b border-slate-100 p-2";
        node.textContent = value ?? "—";
        return node;
    }

    async function request(url, options = {}) {
        const response = await fetch(url, { ...options, cache: "no-store", credentials: "same-origin" });
        const result = response.headers.get("content-type")?.includes("application/json")
            ? await response.json() : {};
        if (!response.ok) {
            throw new Error(typeof result.detail === "string" ? result.detail
                : response.status === 401 ? "Recharge la page et connecte-toi au Manager."
                : "Erreur HTTP " + response.status);
        }
        return result;
    }

    async function loadDevices() {
        const { devices } = await request("/api/devices");
        const firmware = element("archive-firmware");
        router.replaceChildren(new Option("Choisir un routeur", ""));
        firmware.replaceChildren();
        for (const device of devices) {
            router.add(new Option(device.name + " — " + device.ip, device.ip));
            const row = firmware.insertRow();
            [device.name, device.ip, device.ros_version, device.firmware].forEach((value) => cell(row, value));
        }
        if (!devices.length) cell(firmware.insertRow(), "Aucun équipement enregistré.").colSpan = 4;
    }

    function choose(entry) {
        selected = entry ? { ...entry, source: source.value } : null;
        element("archive-selection").textContent = entry ? "#" + entry.id + " " + entry.label : "Aucune";
        push.disabled = !entry || busy;
    }

    async function loadPage(wanted) {
        const version = ++listVersion;
        choose(null);
        prev.disabled = next.disabled = true;
        const result = await request("/api/archive/" + source.value + "?page=" + wanted);
        if (version !== listVersion) return;
        const rows = element("archive-rows");
        rows.replaceChildren();
        for (const entry of result.items) {
            const row = rows.insertRow();
            const radio = document.createElement("input");
            radio.type = "radio";
            radio.name = "archive-entry";
            const label = document.createElement("label");
            label.className = "flex items-center gap-2";
            label.append(radio, "#" + entry.id + " " + entry.label);
            cell(row, "").append(label);
            cell(row, entry.status);
            cell(row, entry.serial_number || entry.ip);
            cell(row, entry.created_at ? new Date(entry.created_at).toLocaleString("fr-FR") : "—");
            radio.addEventListener("change", () => choose(entry));
        }
        if (!result.items.length) cell(rows.insertRow(), "Aucune configuration dans cette source.").colSpan = 4;
        page = wanted;
        element("archive-page").textContent = "Page " + page;
        element("archive-port").textContent = result.api_port;
        prev.disabled = page === 1;
        next.disabled = !result.has_next;
        element("archive-content").hidden = false;
        feedback.textContent = "";
    }

    function showError(error) {
        feedback.textContent = error.message;
    }

    element("open-archive").addEventListener("click", () => {
        panel.showModal();
        feedback.textContent = "Chargement…";
        loadDevices().catch(showError);
        loadPage(1).catch(showError);
    });
    panel.addEventListener("close", () => {
        ++listVersion;
        choose(null);
        element("archive-content").hidden = true;
        if (!busy) feedback.textContent = "";
    });
    source.addEventListener("change", () => loadPage(1).catch(showError));
    prev.addEventListener("click", () => loadPage(page - 1).catch(showError));
    next.addEventListener("click", () => loadPage(page + 1).catch(showError));
    router.addEventListener("change", () => { if (router.value) manualIp.value = ""; });
    manualIp.addEventListener("input", () => { if (manualIp.value.trim()) router.value = ""; });

    element("archive-deploy").addEventListener("submit", async (event) => {
        event.preventDefault();
        const target = manualIp.value.trim() || router.value;
        if (!selected || busy) return;
        if (!target) {
            feedback.textContent = "Choisis un routeur ou saisis son IP.";
            return;
        }
        const job = selected;
        busy = push.disabled = true;
        feedback.textContent = "Envoi de la configuration #" + job.id + " vers " + target + "…";
        try {
            const result = await request("/api/archive/" + job.source + "/" + job.id + "/deploy", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ ip: target }),
            });
            feedback.textContent = (result.success ? "Déploiement réussi" : "Échec du déploiement")
                + " vers " + target + " · Rapport #" + result.report_id;
        } catch (error) {
            showError(error);
        } finally {
            busy = false;
            push.disabled = !selected;
        }
    });
})();
