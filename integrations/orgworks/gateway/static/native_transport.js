"use strict";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ORGANIZATIONS = /^(dank|psyche)$/;
const MAX_QUEUE = 16;
const OPERATIONS = new Map([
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

function cloneState(value) {
    return JSON.parse(JSON.stringify(value));
}

function createTransport({
    parentOrigin,
    csrf: initialCsrf,
    fetchImpl = fetch,
    postMessage,
    randomUUID = () => crypto.randomUUID(),
}) {
    let csrf = initialCsrf || "";
    let state = {};
    let operator;
    let currentOrganization;
    let lastWrite;
    let sequence = 0;
    let requestCounter = 0;
    let generation = 0;
    let sessionGeneration = 0;
    let statusEpoch = 0;
    let running = false;
    let logoutPending = false;
    const queue = [];

    function reply(operation, status, meta = {}) {
        sequence += 1;
        postMessage({
            type: "orgworks-response",
            sequence,
            requestSequence: meta.requestSequence,
            operation,
            organization: meta.organization,
            requestId: meta.requestId,
            status,
            busy: queue.length > 0,
            refreshError: Boolean(meta.refreshError),
            refreshStatus: meta.refreshStatus,
            state: cloneState(state),
        }, parentOrigin);
    }

    async function query(path, method = "GET", body) {
        const response = await fetchImpl(path, {
            method,
            redirect: "error",
            cache: "no-store",
            headers: {"Content-Type": "application/json", "X-OrgWorks-CSRF": csrf},
            body: body === undefined ? undefined : JSON.stringify(body),
        });
        const contentType = response.headers?.get?.("Content-Type") || "";
        const result = contentType.includes("application/json")
            ? await response.json()
            : {};
        return {status: response.status, result};
    }

    function withIdempotencyKey(operation, path, body) {
        const fingerprint = JSON.stringify([operation, path, body]);
        if (lastWrite?.fingerprint !== fingerprint) {
            lastWrite = {fingerprint, key: randomUUID()};
        }
        return {...body, idempotency_key: lastWrite.key};
    }

    function clearSession() {
        csrf = "";
        state = {};
        operator = undefined;
        currentOrganization = undefined;
        lastWrite = undefined;
        generation += 1;
        sessionGeneration += 1;
        statusEpoch += 1;
        queue.length = 0;
    }

    function baseState(organization) {
        return operator ? {organization, operator} : {organization};
    }

    function dropQueuedForOrg(org) {
        for (let i = queue.length - 1; i >= 0; i -= 1) {
            if (queue[i].operation !== "operator" && queue[i].organization === org) queue.splice(i, 1);
        }
    }

    async function performLogout(requestSequence) {
        if (logoutPending) return;
        logoutPending = true;
        generation += 1;
        sessionGeneration += 1;
        statusEpoch += 1;
        queue.length = 0;
        const logoutGen = sessionGeneration;
        try {
            const {status} = await query("/panel/logout", "POST");
            if (status === 204 || status === 403 || status === 401) {
                csrf = "";
                state = {};
                operator = undefined;
                currentOrganization = undefined;
                lastWrite = undefined;
            }
            if (logoutGen === sessionGeneration) {
                reply("logout", status, {requestSequence});
            }
        } catch {
            if (logoutGen === sessionGeneration) {
                reply("logout", 503, {requestSequence});
            }
        } finally {
            logoutPending = false;
        }
    }

    async function execute(entry) {
        const {operation, organization, requestId, requestSequence, entryGen, entrySessionGen, entryStatusEpoch} = entry;
        if (entrySessionGen !== sessionGeneration) return;
        if (operation !== "operator" && entryGen !== generation) return;
        if (operation === "status" && entryStatusEpoch !== statusEpoch) return;
        if (!csrf) {
            clearSession();
            reply(operation, 401, {organization, requestId, requestSequence});
            return;
        }

        if (operation === "operator") {
            let status;
            let result;
            try {
                ({status, result} = await query("/v1/operator", "GET"));
            } catch {
                if (entrySessionGen !== sessionGeneration) return;
                reply("operator", 503, {organization: currentOrganization, requestSequence});
                return;
            }
            if (entrySessionGen !== sessionGeneration) return;
            if (status === 401) {
                clearSession();
                reply("operator", 401, {requestSequence});
                return;
            }
            if (status === 403) {
                operator = undefined;
                state = currentOrganization ? {organization: currentOrganization} : {};
                reply("operator", 403, {organization: currentOrganization, requestSequence});
                return;
            }
            if (status === 200) {
                operator = result;
                state.operator = result;
            }
            reply("operator", status, {organization: currentOrganization, requestSequence});
            return;
        }

        const [method, suffix] = OPERATIONS.get(operation);
        const base = `/v1/organizations/${organization}`;
        const path = base + suffix.replace("{id}", requestId || "");
        let body = method === "POST" ? entry.body : undefined;
        if (operation === "submit" || operation === "credential") {
            body = withIdempotencyKey(operation, path, body);
        }

        let status;
        let result;
        try {
            ({status, result} = await query(path, method, body));
        } catch {
            if (entryGen !== generation) return;
            if (operation === "status" && entryStatusEpoch !== statusEpoch) return;
            reply(operation, 503, {organization, requestId, requestSequence});
            return;
        }

        if (entryGen !== generation) return;
        if (operation === "status" && entryStatusEpoch !== statusEpoch) return;

        if (status === 401) {
            clearSession();
            reply(operation, 401, {organization, requestId, requestSequence});
            return;
        }
        if (status === 403) {
            state = baseState(organization);
            dropQueuedForOrg(organization);
            reply(operation, 403, {organization, requestId, requestSequence});
            return;
        }

        if (status >= 300) {
            reply(operation, status, {organization, requestId, requestSequence});
            return;
        }

        if (operation === "workspace") {
            state.workspace = result;
            reply(operation, status, {organization, requestId, requestSequence});
            return;
        }
        if (operation === "status") {
            state.request = result;
            if (result?.id) state.lastCommittedRequestId = result.id;
            reply(operation, status, {organization, requestId, requestSequence});
            return;
        }
        if (operation === "preview" || operation === "people") {
            state[operation] = result;
            reply(operation, status, {organization, requestId, requestSequence});
            return;
        }

        // Write committed on backend. Refresh workspace and request without repeating the write.
        const id = operation === "submit" ? result?.id : requestId;
        if (id) state.lastCommittedRequestId = id;
        const [workspaceRes, requestRes] = await Promise.all([
            query(base + "/workspace").catch(() => ({status: 503, result: {}})),
            id ? query(base + "/requests/" + id).catch(() => ({status: 503, result: {}}))
                : Promise.resolve({status: 503, result: {}}),
        ]);

        if (entryGen !== generation) return;
        if (workspaceRes.status === 401 || requestRes.status === 401) {
            clearSession();
            reply(operation, 401, {organization, requestId: id, requestSequence});
            return;
        }
        if (workspaceRes.status === 403 || requestRes.status === 403) {
            state = baseState(organization);
            dropQueuedForOrg(organization);
            reply(operation, 403, {organization, requestId: id, requestSequence});
            return;
        }

        let refreshError = false;
        let refreshStatus = 200;
        if (workspaceRes.status === 200) {
            state.workspace = workspaceRes.result;
        } else {
            refreshError = true;
            refreshStatus = workspaceRes.status;
        }
        if (requestRes.status === 200) {
            state.request = requestRes.result;
        } else {
            refreshError = true;
            refreshStatus = requestRes.status;
        }

        reply(operation, status, {
            organization,
            requestId: id,
            requestSequence,
            refreshError,
            refreshStatus: refreshError ? refreshStatus : undefined,
        });
    }

    async function drain() {
        if (running) return;
        running = true;
        try {
            while (queue.length > 0) {
                const next = queue.shift();
                await execute(next);
            }
        } finally {
            running = false;
            if (queue.length > 0) {
                void drain();
            }
        }
    }

    function handleMessage(data) {
        if (data?.type !== "orgworks-request") return Promise.resolve();
        const {operation, organization, requestId} = data;
        requestCounter += 1;
        const requestSequence = requestCounter;

        if (!csrf) {
            clearSession();
            reply(operation, 401, {organization, requestId, requestSequence});
            return Promise.resolve();
        }

        if (operation === "logout") {
            return performLogout(requestSequence);
        }

        if (operation === "operator") {
            for (let i = queue.length - 1; i >= 0; i -= 1) {
                if (queue[i].operation === "operator") queue.splice(i, 1);
            }
            if (queue.length >= MAX_QUEUE) {
                reply("operator", 429, {requestSequence});
                return Promise.resolve();
            }
            queue.push({
                operation: "operator",
                requestSequence,
                entryGen: generation,
                entrySessionGen: sessionGeneration,
                entryStatusEpoch: statusEpoch,
            });
            return drain();
        }

        if (typeof organization !== "string" || !ORGANIZATIONS.test(organization)) {
            return Promise.resolve();
        }
        const route = OPERATIONS.get(operation);
        if (!route || (route[1].includes("{id}") &&
            (typeof requestId !== "string" || !UUID.test(requestId)))) {
            return Promise.resolve();
        }

        if (currentOrganization !== organization) {
            currentOrganization = organization;
            state = baseState(organization);
            generation += 1;
            statusEpoch += 1;
            for (let i = queue.length - 1; i >= 0; i -= 1) {
                if (queue[i].operation !== "operator") queue.splice(i, 1);
            }
        }

        if (operation === "status") {
            statusEpoch += 1;
            for (let i = queue.length - 1; i >= 0; i -= 1) {
                if (queue[i].operation === "status" && queue[i].organization === organization) {
                    queue.splice(i, 1);
                }
            }
        } else if (operation === "workspace") {
            for (let i = queue.length - 1; i >= 0; i -= 1) {
                if (queue[i].operation === "workspace" && queue[i].organization === organization) {
                    queue.splice(i, 1);
                }
            }
        }

        if (queue.length >= MAX_QUEUE) {
            reply(operation, 429, {organization, requestId, requestSequence});
            return Promise.resolve();
        }

        queue.push({
            operation,
            organization,
            requestId,
            body: data.body,
            requestSequence,
            entryGen: generation,
            entrySessionGen: sessionGeneration,
            entryStatusEpoch: statusEpoch,
        });
        return drain();
    }

    function init() {
        reply("session", csrf ? 200 : 401);
    }

    return {handleMessage, init};
}

if (typeof window !== "undefined" && typeof document !== "undefined") {
    const parentOrigin = document.querySelector('meta[name="orgworks-parent"]').content;
    const csrf = document.querySelector('meta[name="orgworks-csrf"]').content;
    const transport = createTransport({
        parentOrigin,
        csrf,
        fetchImpl: (...args) => fetch(...args),
        postMessage: (payload, targetOrigin) => window.parent.postMessage(payload, targetOrigin),
    });

    window.addEventListener("message", ({source, origin, data}) => {
        if (window.parent === window || source !== window.parent || origin !== parentOrigin) return;
        void transport.handleMessage(data);
    });

    if (window.parent !== window) transport.init();
}

if (typeof module !== "undefined" && module.exports) {
    module.exports = {createTransport};
}
