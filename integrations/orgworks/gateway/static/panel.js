"use strict";

const form = document.querySelector("form");
const csrf = document.querySelector('meta[name="csrf"]').content;
const feedback = document.querySelector("#feedback");
const result = document.querySelector("#result");
const submit = document.querySelector("#submit");
const approve = document.querySelector("#approve");
const refresh = document.querySelector("#refresh");
const acknowledge = document.querySelector("#acknowledge");
let preview;
let submitted;

async function api(path, method = "GET", body) {
    const response = await fetch(path, {
        method,
        headers: { "Content-Type": "application/json", "X-OrgWorks-CSRF": csrf },
        body: body === undefined ? undefined : JSON.stringify(body),
        redirect: "error",
    });
    if (!response.ok) {
        const error = await response.json();
        throw new Error(error.error || "request_failed");
    }
    return response.status === 204 ? null : response.json();
}

function run(callback) {
    return async event => {
        event.preventDefault();
        feedback.textContent = "";
        try {
            await callback();
        } catch (error) {
            feedback.textContent = error.message;
        }
    };
}

function show(steps) {
    result.textContent = steps.map(step =>
        [step.name, step.provider, step.state || step.checkpoint || "planned"].join(" · ")
    ).join("\n");
}

function clearSelection() {
    preview = undefined;
    submitted = undefined;
    submit.disabled = true;
    approve.disabled = true;
    refresh.disabled = true;
    acknowledge.disabled = true;
}

form.addEventListener("input", clearSelection);
form.addEventListener("submit", run(async () => {
    clearSelection();
    const fields = new FormData(form);
    const org = fields.get("organization");
    const email = fields.get("email");
    const services = fields.get("profile") === "mailbox" ? ["mailbox"] :
        org === "dank" ? ["mailbox", "mailbox_access", "collaboration", "activation"] : ["mailbox", "activation"];
    const base = "/v1/organizations/" + encodeURIComponent(org);
    const plan = await api(base + "/preview", "POST", { email, services });
    show(plan.steps);
    preview = { base, email, services, display_name: fields.get("display_name"), idempotency_key: crypto.randomUUID() };
    submit.disabled = false;
    feedback.textContent = "Dry run complete";
}));

submit.addEventListener("click", run(async () => {
    const { base, ...intent } = preview;
    const created = await api(base + "/requests", "POST", intent);
    submitted = base + "/requests/" + created.id;
    submit.disabled = true;
    approve.disabled = false;
    refresh.disabled = false;
    feedback.textContent = "Request submitted";
}));

async function refreshStatus() {
    const detail = await api(submitted);
    show(detail.steps);
    acknowledge.disabled = !detail.steps.some(step => step.name === "collaboration" && step.state === "awaiting_admin");
}

approve.addEventListener("click", run(async () => {
    await api(submitted + "/approve", "POST");
    approve.disabled = true;
    feedback.textContent = "Request approved";
    await refreshStatus();
}));

refresh.addEventListener("click", run(refreshStatus));
acknowledge.addEventListener("click", run(async () => {
    await api(submitted + "/steps/collaboration/acknowledge", "POST");
    await refreshStatus();
}));

document.querySelector("#logout").addEventListener("click", run(async () => {
    await api("/panel/logout", "POST");
    location.reload();
}));
