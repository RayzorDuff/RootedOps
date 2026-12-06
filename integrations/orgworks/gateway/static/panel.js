"use strict";

const get = id => document.getElementById(id);
const form = get("provision");
const csrf = document.querySelector('meta[name="csrf"]').content;
const feedback = get("feedback");
const organization = get("organization");
const profile = form.elements.profile;
const member = get("member");
const nameField = form.elements.display_name;
const labels = {
    mailbox: "Organizational mailbox", mailbox_access: "Initial webmail access",
    collaboration: "Google Essentials invitation", activation: "Google account activation",
    identity: "Authentik identity", mailflow: "MailFlow mailbox authorization",
    contacts: "Google Contacts consent", credential_scope: "Scoped mailbox credential",
};
const states = {
    planned: "Planned", pending: "Queued", running: "Running", blocked: "Waiting for prerequisites",
    completed: "Completed", skipped: "Skipped", awaiting_admin: "Administrator action required",
    awaiting_user: "User action required", retryable: "Failed · retry queued",
    intervention: "Failed · review required", revoked: "Revoked", pending_provider: "Provider action pending",
    ambiguous: "Uncertain outcome · reconcile before retrying", confirmed: "Confirmed",
};
const providerNames = {
    purelymail: "PurelyMail", google_workspace: "Google Workspace", google_essentials: "Google Essentials",
    authentik: "Authentik", google_contacts: "Google Contacts", mailflow_managed: "Managed MailFlow",
    mailflow_gmail: "MailFlow Gmail",
};
const instructions = {
    mailbox_access: "The account holder verifies initial webmail access using the approved private handoff.",
    collaboration: "Record the administrator’s invitation after verifying the intended organizational address.",
    activation: "The account holder signs in to Google to finish activation.",
    identity: "The account holder signs in through the approved Authentik source.",
    contacts: "The account holder authorizes Google Contacts separately.",
    mailflow: "Use the approved MailFlow administrator interface for managed assignments, or have the account holder authorize Gmail when applicable. Reconcile the result in MailFlow.",
    credential_scope: "Review the provider’s credential capabilities. Scoped issuance is unavailable.",
};
let base, services = [], preview, selected, pageBefore, busy = false;
let formRevision = 0;
let refreshActive = false;

async function api(path, method = "GET", body) {
    const response = await fetch(path, {
        method, headers: {"Content-Type": "application/json", "X-OrgWorks-CSRF": csrf},
        body: body === undefined ? undefined : JSON.stringify(body), redirect: "error",
    });
    if (!response.ok) {
        const messages = {
            400: "Check the request fields.",
            401: "Your OrgWorks session expired. Reload the page to sign in again.",
            403: "You do not have access to this organization or action.",
            404: "This request is unavailable.",
            409: "The request conflicts with its current state. Refresh and check prerequisites.",
        };
        throw new Error(messages[response.status] || "OrgWorks is temporarily unavailable.");
    }
    return response.status === 204 ? null : response.json();
}

function run(callback) {
    return async event => {
        event?.preventDefault();
        if (busy) return;
        busy = true;
        organization.disabled = true;
        feedback.textContent = "";
        try { await callback(); }
        catch (error) { feedback.textContent = error.message; }
        finally {
            busy = false;
            organization.disabled = false;
        }
    };
}

function append(parent, tag, text) {
    const element = document.createElement(tag);
    element.textContent = text;
    parent.append(element);
    return element;
}

function list(parent, title, entries) {
    append(parent, "h4", title);
    const ul = append(parent, "ul", "");
    for (const entry of entries.length ? entries : ["None recorded"]) append(ul, "li", entry);
    return ul;
}

function stepText(step) {
    const state = step.state || "planned";
    const waiting = step.state || step.checkpoint;
    const notes = [labels[step.name] || step.name, providerNames[step.provider] || step.provider, states[state] || state];
    if (step.prerequisites?.length) notes.push("Requires " + step.prerequisites.map(key => labels[key] || key).join(", "));
    if (waiting?.startsWith("awaiting_") && instructions[step.name]) notes.push(instructions[step.name]);
    return notes.join(" · ");
}

function resetPreview() {
    formRevision += 1;
    preview = undefined;
    get("submit").disabled = true;
    get("preview").replaceChildren();
}

function defaults() {
    const preset = profile.value === "onboarding" ?
        ["mailbox", "mailbox_access", "collaboration", "activation"] : ["mailbox"];
    for (const option of get("service-options").querySelectorAll("input")) {
        option.checked = preset.includes(option.value);
    }
}

function renderServices() {
    const options = get("service-options");
    options.replaceChildren();
    for (const service of services) {
        const label = append(options, "label", "");
        const input = append(label, "input", "");
        input.type = "checkbox";
        input.name = "service";
        input.value = service.name;
        append(label, "span", labels[service.name] + (service.provider === "mailflow_managed" ? " · Administrator action" : ""));
        input.addEventListener("change", () => {
            profile.value = "custom";
            if (!input.checked) return;
            const require = key => {
                const prerequisite = options.querySelector(`[value="${CSS.escape(key)}"]`);
                prerequisite.checked = true;
                services.find(item => item.name === key).prerequisites.forEach(require);
            };
            service.prerequisites.forEach(require);
        });
    }
    defaults();
}

async function loadRequests(older = false) {
    const page = await api(base + "/workspace" + (older ? "?before=" + encodeURIComponent(pageBefore) : ""));
    services = page.services;
    if (!older) get("requests").replaceChildren();
    if (!older && !page.requests.length) append(get("requests"), "p", "No requests in this organization.");
    for (const row of page.requests) {
        const summary = row.approved_at ? row.states.map(state => states[state] || state).join(", ") : "Awaiting approval";
        const item = append(get("requests"), "button", `${row.display_name} · ${row.email} · ${summary}`);
        item.type = "button";
        item.addEventListener("click", run(async () => {
            await openRequest(base + "/requests/" + row.id);
            get("detail-title").focus();
        }));
    }
    pageBefore = page.requests.at(-1)?.sequence;
    get("older").hidden = page.requests.length < 25;
}

async function switchOrganization() {
    base = "/v1/organizations/" + organization.value;
    selected = undefined;
    refreshActive = false;
    form.elements.email.placeholder = organization.value === "dank" ? "name@dankmushrooms.net" : "name@rootedpsyche.org";
    services = [];
    get("requests").replaceChildren();
    get("older").hidden = true;
    get("detail").hidden = true;
    get("detail-results").replaceChildren();
    member.replaceChildren();
    get("member-query").value = "";
    resetPreview();
    renderServices();
    get("dry-run").disabled = true;
    await loadRequests();
    renderServices();
    get("dry-run").disabled = false;
}

function personMode() {
    const existing = get("person-mode").value === "existing";
    get("lookup").hidden = !existing;
    nameField.readOnly = existing;
    nameField.value = "";
    resetPreview();
}

organization.addEventListener("change", run(switchOrganization));
get("older").addEventListener("click", run(() => loadRequests(true)));
get("person-mode").addEventListener("change", personMode);
profile.addEventListener("change", () => { if (profile.value !== "custom") defaults(); });
form.addEventListener("input", resetPreview);
member.addEventListener("change", () => { nameField.value = member.selectedOptions[0]?.dataset.name || ""; });
get("find").addEventListener("click", run(async () => {
    member.replaceChildren();
    nameField.value = "";
    resetPreview();
    const {people} = await api(base + "/people/search", "POST", {query: get("member-query").value});
    append(member, "option", "Choose an active organization member").value = "";
    for (const person of people) {
        const option = append(member, "option", `${person.display_name} · ${person.mailboxes.join(", ") || "No recorded mailbox"} · ${person.linked ? "Linked identity" : "No linked identity"}`);
        option.value = person.id;
        option.dataset.name = person.display_name;
    }
    feedback.textContent = people.length ? "Select the person explicitly before previewing." : "No active members matched.";
}));

form.addEventListener("submit", run(async () => {
    resetPreview();
    const fields = new FormData(form);
    const existing = get("person-mode").value === "existing";
    if (existing && !member.value) throw new Error("Select the existing person to associate.");
    const email = fields.get("email");
    const requested = fields.getAll("service");
    const displayName = nameField.value;
    const person = existing ? member.value : undefined;
    const revision = formRevision;
    const plan = await api(base + "/preview", "POST", {email, services: requested});
    if (formRevision !== revision) return;
    const previewPanel = get("preview");
    append(previewPanel, "p", [displayName, email,
        existing ? "Associate with the selected member" : "Create a new person record"].join(" · "));
    list(previewPanel, "Planned services", plan.steps.map(stepText));
    list(previewPanel, "Skipped services", services.filter(item => !requested.includes(item.name))
        .map(item => labels[item.name]));
    preview = {email, services: requested, display_name: displayName, idempotency_key: crypto.randomUUID()};
    if (person) preview.existing_person = person;
    get("submit").disabled = false;
    feedback.textContent = "Dry run complete";
}));

function confirmAction(message, action) {
    const box = get("confirmation");
    box.replaceChildren();
    append(box, "p", message);
    const accept = append(box, "button", "Confirm");
    const cancel = append(box, "button", "Cancel");
    accept.addEventListener("click", run(async () => {
        box.replaceChildren();
        await action();
    }));
    cancel.addEventListener("click", () => box.replaceChildren());
    accept.focus();
}

function dependencyOrder(steps) {
    const pending = [...steps];
    const ordered = [];
    const placed = new Set();
    while (pending.length) {
        const next = pending.findIndex(step => (step.prerequisites || []).every(name => placed.has(name)));
        if (next < 0) return [...ordered, ...pending];
        const [step] = pending.splice(next, 1);
        placed.add(step.name);
        ordered.push(step);
    }
    return ordered;
}

async function openRequest(path) {
    const detail = await api(path);
    selected = path;
    get("detail").hidden = false;
    get("confirmation").replaceChildren();
    get("detail-title").textContent = [detail.display_name, detail.email].join(" · ");
    const body = get("detail-results");
    body.replaceChildren();
    append(body, "p", detail.approved ? "Approval complete" : "Awaiting approval");
    const steps = dependencyOrder(detail.steps);
    const next = steps.find(step => ["awaiting_admin", "awaiting_user", "intervention"].includes(step.state));
    const complete = steps.every(step => ["completed", "skipped"].includes(step.state));
    const revoked = steps.some(step => step.state === "revoked");
    refreshActive = detail.approved && !complete && !revoked;
    if (detail.approved) {
        append(body, "p", revoked ? "Access revoked" : complete ? "Provisioning complete" :
            next ? "Provisioning needs attention" : "Provisioning in progress");
        if (next) append(body, "p", "Next action: " + (labels[next.name] || next.name));
    }
    append(body, "p", detail.association ? "Associated with an existing member" : "New person request");
    list(body, "Provisioning steps", steps.map(stepText)).id = "provisioning-steps";
    list(body, "Entitlements", detail.entitlements.map(item => `${labels[item.name]} · ${item.revoked ? "Revoked" : "Active"}`));
    if (detail.credential_actions.length || detail.offboarding.length) {
        list(body, "Lifecycle", [...detail.credential_actions.map(item => `${item.action} · ${states[item.state] || item.state}`),
            ...detail.offboarding.map(item => `${labels[item.step]} · ${states[item.state] || item.state}`)]);
    }
    list(body, "Recent history", detail.history.map(item => [
        new Date(item.recorded_at).toLocaleString(), labels[item.step] || "Request",
        states[item.state] || item.state, item.actor || "Worker",
    ].join(" · ")));
    get("approve").disabled = detail.approved;
    get("refresh").disabled = false;
    get("acknowledge").hidden = !detail.steps.some(step => step.name === "collaboration" && step.state === "awaiting_admin");
    get("offboard").hidden = !detail.can_offboard;
    const actions = get("credential-actions");
    actions.replaceChildren();
    for (const operation of detail.credential_operations) {
        const button = append(actions, "button", `Plan credential ${operation === "issue" ? "issuance" : operation === "rotate" ? "rotation" : "revocation"}`);
        button.type = "button";
        button.addEventListener("click", () => {
            confirmAction("Record this credential action for administrator reconciliation?", async () => {
                await api(path + "/credential-actions", "POST", {operation, idempotency_key: crypto.randomUUID()});
                await openRequest(path);
            });
        });
    }
}

get("submit").addEventListener("click", run(async () => {
    if (!preview) return;
    const created = await api(base + "/requests", "POST", preview);
    resetPreview();
    await loadRequests();
    await openRequest(base + "/requests/" + created.id);
    get("detail-title").focus();
    feedback.textContent = "Request submitted";
}));
get("approve").addEventListener("click", run(async () => {
    await api(selected + "/approve", "POST");
    await loadRequests();
    await openRequest(selected);
    feedback.textContent = "Request approved";
}));
get("refresh").addEventListener("click", run(async () => {
    await loadRequests();
    await openRequest(selected);
}));
get("acknowledge").addEventListener("click", run(async () => {
    await api(selected + "/steps/collaboration/acknowledge", "POST");
    await openRequest(selected);
}));
get("offboard").addEventListener("click", () => {
    const path = selected;
    confirmAction("Revoke this person’s access for the selected organization? Provider actions may remain pending.", async () => {
        await api(path + "/offboard", "POST");
        feedback.textContent = "Organization access revoked locally. Review pending provider actions below.";
        await openRequest(path);
        await loadRequests();
    });
});
get("logout").addEventListener("click", run(async () => {
    await api("/panel/logout", "POST");
    location.reload();
}));
run(switchOrganization)();

setInterval(async () => {
    if (!refreshActive || busy || document.hidden || get("confirmation").childElementCount) return;
    busy = true;
    try { await openRequest(selected); }
    catch { refreshActive = false; }
    finally { busy = false; }
}, 15000);
