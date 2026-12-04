"use strict";

const parentOrigin = document.querySelector('meta[name="orgworks-parent"]').content;
let csrf = document.querySelector('meta[name="orgworks-csrf"]').content;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const operations = new Map([
    ["workspace", ["GET", "/workspace"]],
    ["preview", ["POST", "/preview"]],
    ["people", ["POST", "/people/search"]],
    ["submit", ["POST", "/requests"]],
    ["status", ["GET", "/requests/{id}"]],
    ["approve", ["POST", "/requests/{id}/approve"]],
    ["acknowledge", ["POST", "/requests/{id}/steps/collaboration/acknowledge"]],
    ["credential", ["POST", "/requests/{id}/credential-actions"]],
    ["offboard", ["POST", "/requests/{id}/offboard"]],
]);
let state = {};
let active = false;
let lastWrite;

function reply(operation, status) {
    window.parent.postMessage({type: "orgworks-response", operation, status, state}, parentOrigin);
}

async function query(path, method = "GET", body) {
    const response = await fetch(path, {
        method, redirect: "error", cache: "no-store",
        headers: {"Content-Type": "application/json", "X-OrgWorks-CSRF": csrf},
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    const result = response.headers.get("Content-Type")?.includes("application/json")
        ? await response.json() : {};
    return {status: response.status, result};
}

function withIdempotencyKey(operation, path, body) {
    const fingerprint = JSON.stringify([operation, path, body]);
    if (lastWrite?.fingerprint !== fingerprint) {
        lastWrite = {fingerprint, key: crypto.randomUUID()};
    }
    return {...body, idempotency_key: lastWrite.key};
}

window.addEventListener("message", async ({source, origin, data}) => {
    if (window.parent === window || source !== window.parent || origin !== parentOrigin ||
        data?.type !== "orgworks-request" || active) return;

    const {operation, organization, requestId} = data;
    if (!csrf) {
        reply(operation, 401);
        return;
    }
    if (operation === "logout") {
        active = true;
        try {
            const {status} = await query("/panel/logout", "POST");
            if (status === 204 || status === 403) {
                csrf = "";
                state = {};
                lastWrite = undefined;
            }
            reply(operation, status);
        } catch {
            reply(operation, 503);
        } finally {
            active = false;
        }
        return;
    }
    if (typeof organization !== "string" || !/^(dank|psyche)$/.test(organization)) return;
    const route = operations.get(operation);
    if (!route || (route[1].includes("{id}") &&
        (typeof requestId !== "string" || !uuid.test(requestId)))) return;

    if (state.organization !== organization) state = {organization};
    const [method, suffix] = route;
    const base = `/v1/organizations/${organization}`;
    const path = base + suffix.replace("{id}", requestId);
    let body = method === "POST" ? data.body : undefined;
    if (operation === "submit" || operation === "credential") {
        body = withIdempotencyKey(operation, path, body);
    }

    active = true;
    try {
        const {status, result} = await query(path, method, body);
        if (status === 401 || status === 403) state = {organization};
        if (status < 300) {
            if (operation === "workspace") {
                state.workspace = result;
            } else if (operation === "status") {
                state.request = result;
            } else if (operation === "preview" || operation === "people") {
                state[operation] = result;
            } else {
                const id = operation === "submit" ? result.id : requestId;
                const [workspace, request] = await Promise.all([
                    query(base + "/workspace"), query(base + "/requests/" + id),
                ]);
                state.workspace = workspace.status === 200 ? workspace.result : undefined;
                state.request = request.status === 200 ? request.result : undefined;
            }
        }
        reply(operation, status);
    } catch {
        reply(operation, 503);
    } finally {
        active = false;
    }
});

if (window.parent !== window) reply("session", csrf ? 200 : 401);
