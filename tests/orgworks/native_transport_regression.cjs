"use strict";

const assert = require("node:assert/strict");
const {createTransport} = require("../../integrations/orgworks/gateway/static/native_transport.js");

const ORIGIN = "https://panel.orgworks.test:18446";
const REQ_A = "11111111-1111-4111-8111-111111111111";
const REQ_B = "22222222-2222-4222-8222-222222222222";

function jsonResponse(status, body = {}) {
    return {
        status,
        headers: {get: name => (name.toLowerCase() === "content-type" ? "application/json" : null)},
        json: async () => body,
    };
}

function deferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return {promise, resolve, reject};
}

async function flushMicrotasks() {
    for (let i = 0; i < 8; i += 1) {
        await Promise.resolve();
    }
}

async function testSessionInit() {
    const messages = [];
    const t1 = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-1",
        fetchImpl: async () => jsonResponse(200),
        postMessage: (msg, origin) => messages.push({msg, origin}),
    });
    t1.init();
    assert.equal(messages.length, 1);
    assert.equal(messages[0].origin, ORIGIN);
    assert.equal(messages[0].msg.operation, "session");
    assert.equal(messages[0].msg.status, 200);

    const messages2 = [];
    const t2 = createTransport({
        parentOrigin: ORIGIN,
        csrf: "",
        fetchImpl: async () => jsonResponse(200),
        postMessage: (msg, origin) => messages2.push({msg, origin}),
    });
    t2.init();
    assert.equal(messages2[0].msg.status, 401);
}

async function testConcurrentQueueDoesNotDrop() {
    const calls = [];
    const gates = [deferred(), deferred()];
    let idx = 0;
    const messages = [];
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async (path, init) => {
            calls.push({path, method: init.method});
            if (path.endsWith("/preview")) return gates[0].promise;
            if (path.endsWith("/people/search")) return gates[1].promise;
            throw new Error("unexpected path " + path);
        },
        postMessage: msg => messages.push(msg),
        randomUUID: () => `00000000-0000-4000-8000-00000000000${++idx}`,
    });

    const p1 = transport.handleMessage({
        type: "orgworks-request", operation: "preview", organization: "dank",
        body: {email: "a@dankmushrooms.net", services: ["mailbox"]},
    });
    const p2 = transport.handleMessage({
        type: "orgworks-request", operation: "people", organization: "dank",
        body: {query: "Test"},
    });

    await flushMicrotasks();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].path, "/v1/organizations/dank/preview");

    gates[0].resolve(jsonResponse(200, {steps: [{name: "mailbox", provider: "purelymail"}]}));
    await flushMicrotasks();
    assert.equal(calls.length, 2);
    assert.equal(calls[1].path, "/v1/organizations/dank/people/search");
    assert.equal(messages.length, 1);
    assert.equal(messages[0].operation, "preview");
    assert.equal(messages[0].busy, true);
    assert.equal(messages[0].requestSequence, 1);

    gates[1].resolve(jsonResponse(200, {people: [{id: REQ_A, display_name: "Test User"}]}));
    await Promise.all([p1, p2]);
    await flushMicrotasks();

    assert.equal(messages.length, 2);
    assert.equal(messages[1].operation, "people");
    assert.equal(messages[1].busy, false);
    assert.equal(messages[1].requestSequence, 2);
    assert.equal(messages[1].state.preview.steps[0].name, "mailbox");
    assert.equal(messages[1].state.people.people[0].display_name, "Test User");
}

async function testOrganizationSwitchFencesStaleResponse() {
    const dankGate = deferred();
    const psycheGate = deferred();
    const messages = [];
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async path => {
            if (path === "/v1/organizations/dank/workspace") return dankGate.promise;
            if (path === "/v1/organizations/psyche/workspace") return psycheGate.promise;
            throw new Error("unexpected " + path);
        },
        postMessage: msg => messages.push(msg),
    });

    const p1 = transport.handleMessage({type: "orgworks-request", operation: "workspace", organization: "dank"});
    await flushMicrotasks();
    const p2 = transport.handleMessage({type: "orgworks-request", operation: "workspace", organization: "psyche"});
    await flushMicrotasks();

    // Stale dank response resolves first — must be discarded completely.
    dankGate.resolve(jsonResponse(200, {services: [{name: "collaboration"}], requests: [{id: REQ_A, email: "leak@dankmushrooms.net"}]}));
    await flushMicrotasks();
    assert.equal(messages.length, 0);

    psycheGate.resolve(jsonResponse(200, {services: [{name: "mailbox"}], requests: []}));
    await Promise.all([p1, p2]);
    await flushMicrotasks();

    assert.equal(messages.length, 1);
    assert.equal(messages[0].organization, "psyche");
    assert.equal(messages[0].state.organization, "psyche");
    assert.equal(messages[0].state.workspace.services[0].name, "mailbox");
    assert.deepEqual(messages[0].state.workspace.requests, []);
}

async function testDelayedStatusDoesNotOverwriteNewerSelection() {
    const gateA = deferred();
    const gateB = deferred();
    const messages = [];
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async path => {
            if (path.endsWith(REQ_A)) return gateA.promise;
            if (path.endsWith(REQ_B)) return gateB.promise;
            throw new Error("unexpected " + path);
        },
        postMessage: msg => messages.push(msg),
    });

    const p1 = transport.handleMessage({type: "orgworks-request", operation: "status", organization: "dank", requestId: REQ_A});
    await flushMicrotasks();
    const p2 = transport.handleMessage({type: "orgworks-request", operation: "status", organization: "dank", requestId: REQ_B});
    await flushMicrotasks();

    gateA.resolve(jsonResponse(200, {id: REQ_A, email: "old@dankmushrooms.net", steps: []}));
    await flushMicrotasks();
    assert.equal(messages.length, 0);

    gateB.resolve(jsonResponse(200, {id: REQ_B, email: "new@dankmushrooms.net", steps: []}));
    await Promise.all([p1, p2]);
    await flushMicrotasks();

    assert.equal(messages.length, 1);
    assert.equal(messages[0].requestId, REQ_B);
    assert.equal(messages[0].state.request.id, REQ_B);
}

async function testPostWriteRefreshFailureDoesNotRepeatWrite() {
    const calls = [];
    const messages = [];
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async (path, init) => {
            calls.push({path, method: init.method, body: init.body ? JSON.parse(init.body) : undefined});
            if (path === "/v1/organizations/dank/requests" && init.method === "POST") {
                return jsonResponse(201, {id: REQ_A});
            }
            if (path === "/v1/organizations/dank/workspace") {
                return jsonResponse(200, {services: [{name: "mailbox"}], requests: [{id: REQ_A, email: "a@dankmushrooms.net"}]});
            }
            if (path === `/v1/organizations/dank/requests/${REQ_A}`) {
                throw new Error("transient refresh network error");
            }
            throw new Error("unexpected " + path);
        },
        postMessage: msg => messages.push(msg),
        randomUUID: () => "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    });

    await transport.handleMessage({
        type: "orgworks-request",
        operation: "submit",
        organization: "dank",
        body: {email: "a@dankmushrooms.net", display_name: "Alice", services: ["mailbox"]},
    });

    const postCalls = calls.filter(c => c.method === "POST");
    assert.equal(postCalls.length, 1, "committed write must not be repeated when refresh fails");
    assert.equal(messages.length, 1);
    assert.equal(messages[0].operation, "submit");
    assert.equal(messages[0].status, 201, "original write status must be preserved");
    assert.equal(messages[0].refreshError, true);
    assert.equal(messages[0].refreshStatus, 503);
    assert.equal(messages[0].requestId, REQ_A);
    assert.equal(messages[0].state.lastCommittedRequestId, REQ_A);
    assert.equal(messages[0].state.workspace.requests.length, 1, "successful workspace refresh must be retained");
}

async function testRetryPreservesIdempotencyKey() {
    const keys = [];
    let attempt = 0;
    let uuidCounter = 0;
    const messages = [];
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async (path, init) => {
            if (path === "/v1/organizations/dank/requests" && init.method === "POST") {
                const parsed = JSON.parse(init.body);
                keys.push(parsed.idempotency_key);
                attempt += 1;
                if (attempt === 1) throw new Error("network timeout");
                return jsonResponse(201, {id: REQ_A});
            }
            if (path === "/v1/organizations/dank/workspace") return jsonResponse(200, {services: [], requests: []});
            if (path === `/v1/organizations/dank/requests/${REQ_A}`) return jsonResponse(200, {id: REQ_A, steps: []});
            throw new Error("unexpected " + path);
        },
        postMessage: msg => messages.push(msg),
        randomUUID: () => `bbbbbbbb-bbbb-4bbb-8bbb-00000000000${++uuidCounter}`,
    });

    const payload = {email: "retry@dankmushrooms.net", display_name: "Retry", services: ["mailbox"]};
    await transport.handleMessage({type: "orgworks-request", operation: "submit", organization: "dank", body: payload});
    assert.equal(messages[0].status, 503);

    await transport.handleMessage({type: "orgworks-request", operation: "submit", organization: "dank", body: payload});
    assert.equal(messages[1].status, 201);
    assert.equal(keys.length, 2);
    assert.equal(keys[0], keys[1], "retry of identical uncommitted write must reuse idempotency_key");

    const differentPayload = {email: "other@dankmushrooms.net", display_name: "Other", services: ["mailbox"]};
    await transport.handleMessage({type: "orgworks-request", operation: "submit", organization: "dank", body: differentPayload});
    assert.notEqual(keys[2], keys[1], "different write intent must allocate a new idempotency_key");
}

async function testLogoutPreemptsInFlightAndClearsState() {
    const slowPreview = deferred();
    const calls = [];
    const messages = [];
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async (path, init) => {
            calls.push({path, method: init.method});
            if (path === "/v1/organizations/dank/preview") return slowPreview.promise;
            if (path === "/panel/logout") return jsonResponse(204);
            throw new Error("unexpected " + path);
        },
        postMessage: msg => messages.push(msg),
    });

    const pPreview = transport.handleMessage({
        type: "orgworks-request", operation: "preview", organization: "dank",
        body: {email: "a@dankmushrooms.net", services: ["mailbox"]},
    });
    const pQueued = transport.handleMessage({
        type: "orgworks-request", operation: "workspace", organization: "dank",
    });
    await flushMicrotasks();

    // Logout while preview is still in flight and workspace is queued.
    await transport.handleMessage({type: "orgworks-request", operation: "logout"});
    assert.equal(messages.length, 1);
    assert.equal(messages[0].operation, "logout");
    assert.equal(messages[0].status, 204);
    assert.deepEqual(messages[0].state, {});

    // Late resolution of pre-logout preview must be ignored; queued workspace must never run.
    slowPreview.resolve(jsonResponse(200, {steps: [{name: "mailbox", provider: "purelymail"}]}));
    await Promise.all([pPreview, pQueued]);
    await flushMicrotasks();
    assert.equal(messages.length, 1);
    assert.equal(calls.filter(c => c.path.endsWith("/workspace")).length, 0);

    // Subsequent operation after logout must fail closed with 401 and empty state.
    await transport.handleMessage({type: "orgworks-request", operation: "workspace", organization: "dank"});
    assert.equal(messages.length, 2);
    assert.equal(messages[1].status, 401);
    assert.deepEqual(messages[1].state, {});
}

async function testAuthorizationFailureClearsOperationalState() {
    const messages = [];
    let phase = "ok";
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async path => {
            if (path === "/v1/organizations/dank/workspace" && phase === "ok") {
                return jsonResponse(200, {services: [{name: "mailbox"}], requests: [{id: REQ_A}]});
            }
            if (path === `/v1/organizations/dank/requests/${REQ_A}` && phase === "403") {
                return jsonResponse(403, {error: "organization_access_denied"});
            }
            if (path === "/v1/organizations/dank/workspace" && phase === "401") {
                return jsonResponse(401, {error: "authentication_required"});
            }
            throw new Error("unexpected " + path + " in phase " + phase);
        },
        postMessage: msg => messages.push(msg),
    });

    await transport.handleMessage({type: "orgworks-request", operation: "workspace", organization: "dank"});
    assert.equal(messages[0].status, 200);
    assert.equal(messages[0].state.workspace.services.length, 1);

    phase = "403";
    await transport.handleMessage({type: "orgworks-request", operation: "status", organization: "dank", requestId: REQ_A});
    assert.equal(messages[1].status, 403);
    assert.deepEqual(messages[1].state, {organization: "dank"});

    phase = "401";
    await transport.handleMessage({type: "orgworks-request", operation: "workspace", organization: "dank"});
    assert.equal(messages[2].status, 401);
    assert.deepEqual(messages[2].state, {});

    // Further calls after 401 must immediately return 401 without calling fetch.
    phase = "must-not-call";
    await transport.handleMessage({type: "orgworks-request", operation: "workspace", organization: "dank"});
    assert.equal(messages[3].status, 401);
    assert.deepEqual(messages[3].state, {});
}

async function testPostWriteRefreshAuthFailureClearsState() {
    const messages = [];
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async (path, init) => {
            if (path === `/v1/organizations/dank/requests/${REQ_A}/approve` && init.method === "POST") {
                return jsonResponse(204);
            }
            return jsonResponse(401, {error: "authentication_required"});
        },
        postMessage: msg => messages.push(msg),
    });

    await transport.handleMessage({type: "orgworks-request", operation: "approve", organization: "dank", requestId: REQ_A});
    assert.equal(messages.length, 1);
    assert.equal(messages[0].status, 401);
    assert.deepEqual(messages[0].state, {});
}

async function testOperatorContextPreservedAcrossSwitchAnd403() {
    const messages = [];
    const operatorBody = {
        display_name: "Synthetic restricted",
        organizations: [{code: "dank", name: "Dank Mushrooms, LLC", domain: "dankmushrooms.net"}],
    };
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async path => {
            if (path === "/v1/operator") return jsonResponse(200, operatorBody);
            if (path === "/v1/organizations/dank/workspace") return jsonResponse(200, {services: [], requests: []});
            if (path === "/v1/organizations/psyche/workspace") return jsonResponse(403, {error: "organization_access_denied"});
            throw new Error("unexpected " + path);
        },
        postMessage: msg => messages.push(msg),
    });

    await Promise.all([
        transport.handleMessage({type: "orgworks-request", operation: "operator", organization: "dank"}),
        transport.handleMessage({type: "orgworks-request", operation: "workspace", organization: "dank"}),
    ]);
    await flushMicrotasks();
    assert.equal(messages.length, 2);
    assert.equal(messages[0].operation, "operator");
    assert.equal(messages[0].state.operator.display_name, "Synthetic restricted");
    assert.equal(messages[1].operation, "workspace");
    assert.equal(messages[1].state.operator.display_name, "Synthetic restricted");

    await transport.handleMessage({type: "orgworks-request", operation: "workspace", organization: "psyche"});
    assert.equal(messages[2].status, 403);
    assert.equal(messages[2].state.organization, "psyche");
    assert.equal(messages[2].state.operator.display_name, "Synthetic restricted");
    assert.equal(messages[2].state.workspace, undefined);
}

async function testOperatorContextClearedOnLogoutAnd401() {
    const messages = [];
    const transport = createTransport({
        parentOrigin: ORIGIN,
        csrf: "csrf-token",
        fetchImpl: async path => {
            if (path === "/v1/operator") {
                return jsonResponse(200, {display_name: "Synthetic global", organizations: []});
            }
            if (path === "/panel/logout") return jsonResponse(204);
            throw new Error("unexpected " + path);
        },
        postMessage: msg => messages.push(msg),
    });

    await transport.handleMessage({type: "orgworks-request", operation: "operator", organization: "dank"});
    assert.equal(messages[0].state.operator.display_name, "Synthetic global");

    await transport.handleMessage({type: "orgworks-request", operation: "logout"});
    assert.equal(messages[1].operation, "logout");
    assert.equal(messages[1].status, 204);
    assert.deepEqual(messages[1].state, {});
}

async function main() {
    const tests = [
        testSessionInit,
        testConcurrentQueueDoesNotDrop,
        testOrganizationSwitchFencesStaleResponse,
        testDelayedStatusDoesNotOverwriteNewerSelection,
        testPostWriteRefreshFailureDoesNotRepeatWrite,
        testRetryPreservesIdempotencyKey,
        testLogoutPreemptsInFlightAndClearsState,
        testAuthorizationFailureClearsOperationalState,
        testPostWriteRefreshAuthFailureClearsState,
        testOperatorContextPreservedAcrossSwitchAnd403,
        testOperatorContextClearedOnLogoutAnd401,
    ];
    for (const testFn of tests) {
        await testFn();
        console.log(`PASS ${testFn.name}`);
    }
    console.log(`Ran ${tests.length} native transport regression tests: OK`);
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
