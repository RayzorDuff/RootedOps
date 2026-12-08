"use strict";

const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");

const [fixture, appsmithHost] = process.argv.slice(2);
const host = "panel.orgworks.test";
const viewer = `https://${host}:18446`;
const cert = fs.readFileSync(fixture + "/server.crt");
const key = fs.readFileSync(fixture + "/server.key");

function finish(response, status, headers = {}) {
    response.writeHead(status, {"Cache-Control": "no-store", ...headers});
    response.end();
}

function checkAdmission(cookie) {
    return new Promise(resolve => {
        const probe = https.get({
            hostname: "127.0.0.1", port: 18443, servername: host, ca: cert,
            path: "/v1/viewer/admission", headers: {Host: host + ":18443", Cookie: cookie || ""},
        }, response => {
            response.resume();
            resolve(response.statusCode);
        });
        probe.setTimeout(10000, () => probe.destroy());
        probe.on("error", () => resolve(502));
    });
}

function permitted(url, app) {
    const path = url.pathname;
    const keys = [...url.searchParams.keys()];
    const only = (...allowed) => new Set(keys).size === keys.length && keys.every(key => allowed.includes(key));
    if (path === app.path || /^\/(?:static|assets)\/[a-zA-Z0-9_./-]+$/.test(path)) return true;
    if (/^\/(?:favicon[^/]*|manifest\.json|env\.js|service-worker\.js|appsmithConfig\.js|pageService\.js)$/.test(path)) return true;
    if (["/api/v1/users/me", "/api/v1/feature-flags", "/api/v1/configs", "/api/v1/tenants/current"].includes(path)) return only();
    if (path === "/api/v1/consolidated-api/view") {
        return keys.length && only("applicationId", "defaultPageId") &&
            (url.searchParams.get("applicationId") ?? app.id) === app.id &&
            (url.searchParams.get("defaultPageId") ?? app.page) === app.page;
    }
    if (path === "/api/v1/pages") {
        return only("pageId", "mode") && url.searchParams.get("pageId") === app.page &&
            url.searchParams.get("mode") === "PUBLISHED";
    }
    if (["/api/v1/actions/view", "/api/v1/actionCollections/view"].includes(path)) {
        return only("applicationId") && url.searchParams.get("applicationId") === app.id;
    }
    return only() && [`/api/v1/pages/${app.page}/view`, `/api/v1/applications/view/${app.id}`].includes(path);
}

const edge = https.createServer({cert, key}, async (request, response) => {
    try {
        if (request.headers.host !== host + ":18446" || !request.url.startsWith("/") ||
            request.url.startsWith("//")) return finish(response, 400);
        if (request.method !== "GET") return finish(response, 403);
        const url = new URL(request.url, viewer);
        const file = fixture + "/native-viewer.json";
        if (!fs.existsSync(file)) return finish(response, 503);
        const app = JSON.parse(fs.readFileSync(file, "utf8"));
        if (!permitted(url, app)) return finish(response, 403);

        const admission = await checkAdmission(request.headers.cookie);
        if (admission !== 204) {
            if (admission === 401 && url.pathname === app.path &&
                request.headers["sec-fetch-mode"] === "navigate") {
                return finish(response, 302, {Location: `https://${host}:18443/panel/login?return=native`});
            }
            return finish(response, [401, 403].includes(admission) ? admission : 503);
        }
        const upstream = http.request({
            host: appsmithHost, port: 80, path: url.pathname + url.search,
            headers: {Host: request.headers.host, "X-Forwarded-Proto": "https",
                      "X-Requested-By": "Appsmith", Accept: request.headers.accept || "*/*"},
        }, result => {
            const headers = {...result.headers, "cache-control": "no-store", "referrer-policy": "no-referrer"};
            delete headers["set-cookie"];
            response.writeHead(result.statusCode, headers);
            result.pipe(response);
        });
        upstream.setTimeout(10000, () => upstream.destroy());
        upstream.on("error", () => finish(response, 502));
        upstream.end();
    } catch {
        finish(response, 503);
    }
});
edge.listen(18446, "127.0.0.1", () => fs.writeFileSync(fixture + "/viewer.pid", String(process.pid)));
