// Runs the real launch page script against a real server, with a minimal stand-in for the DOM.
// Arguments: config JSON file. Used by tests/omnigent_launch_acceptance.py only.
"use strict";
const crypto = require("crypto");
const fs = require("fs");
const vm = require("vm");

const config = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const storage = new Map();
const b64 = (data) => Buffer.from(data).toString("base64url");

function element(tag) {
  return { tag, hidden: false, textContent: "", value: "", children: [], options: [],
    append(...nodes) { this.children.push(...nodes.filter((n) => typeof n !== "string")); },
    add(option) { this.options.push(option); if (this.value === "" && !option.disabled) this.value = option.value; },
    setAttribute() {}, replaceChildren() { this.children = []; } };
}

// Replies dropped once each: after a clone, a session creation and the task message.
const lost = [/\/repositories\/clone$/, /^\/v1\/sessions$/, /\/events$/];

function load(hash) {
  const elements = new Map();
  const page = { redirect: null, $(id) {
    if (!elements.has(id)) elements.set(id, element("div"));
    return elements.get(id);
  } };
  const context = {
    console, URL, URLSearchParams, setTimeout,
    crypto: crypto.webcrypto,
    Option: function Option(text, value) { return { text, value: value === undefined ? text : value }; },
    document: { getElementById: (id) => page.$(id), createElement: element },
    sessionStorage: { getItem: (k) => storage.get(k) || null, setItem: (k, v) => storage.set(k, v),
      removeItem: (k) => storage.delete(k) },
    location: { origin: config.server, pathname: "/agentworks/launch", hash,
      assign: (url) => { page.redirect = String(url); }, reload() {} },
    history: { replaceState() {} },
    fetch: async (path, init) => {
      const response = await fetch(config.server + path,
        { ...init, headers: { ...init.headers, Cookie: config.cookie, Origin: config.server } });
      const lose = lost.findIndex((l) => init.method === "POST" && l.test(path) && response.ok);
      if (lose >= 0) { lost.splice(lose, 1); throw new Error("synthetic lost reply"); }
      return response;
    },
  };
  const script = fs.readFileSync(config.script, "utf8").replace("host=github.com", `host=${config.gitHost}`)
    .replace("`https://github.com/${name}.git`", `\`https://${config.gitHost}/\${name}.git\``);
  vm.runInNewContext(script, context);
  return page;
}

async function until(what, check) {
  for (let i = 0; i < 600; i += 1) {
    if (check()) return;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`Timed out waiting for ${what}`);
}

// The operator consents at the identity provider; only a code comes back to the page.
async function approve(page) {
  page.$("approve").onclick();
  const granted = await (await fetch(config.consent, { method: "POST",
    body: new URLSearchParams({ url: page.redirect }) })).json();
  return load(`#${new URLSearchParams(granted)}`);
}

(async () => {
  let page = load("");
  await until("the form", () => page.$("form").hidden === false && page.$("repositories").children.length);
  page.$("project").value = "Synthetic project";
  page.$("agent").value = page.$("agent").options.find((o) => o.text === config.agent).value;
  page.$("task").value = config.task;
  page.$("hours").value = "2";
  page.$("issue").value = "7";
  const [name, access] = page.$("repositories").children[0].children;
  name.value = config.repository;
  access.value = "develop";
  await page.$("form").onsubmit({ preventDefault() {} });
  if (page.$("review").hidden) throw new Error(`No review: ${page.$("error").textContent}`);
  console.log(`--- plan shown for approval ---\n${page.$("summary").textContent}`);
  if (!/STEP 1 of 2/.test(page.$("summary").textContent)) throw new Error("Authorization was not separate");

  // A refused approval keeps what was entered: preview again without retyping.
  page.$("approve").onclick();
  const returned = new URL(page.redirect).searchParams.get("state");
  page = load(`#${new URLSearchParams({ code: "not-a-code", state: returned })}`);
  await until("the refusal", () => page.$("error").textContent && page.$("form").hidden === false);
  const [kept] = page.$("repositories").children[0].children;
  if (!/could not be exchanged/.test(page.$("error").textContent) || page.$("task").value !== config.task
      || page.$("project").value !== "Synthetic project" || kept.value !== config.repository
      || String(page.$("issue").value) !== "7") throw new Error(`Entries were lost: ${page.$("error").textContent}`);
  await page.$("form").onsubmit({ preventDefault() {} });

  page = await approve(page);
  await until("the launch plan", () => /Workspace:/.test(page.$("summary").textContent)
    || page.$("error").textContent);
  console.log(`--- plan shown for approval ---\n${page.$("summary").textContent}`);
  page = await approve(page);
  await until("the launch", () => /Task sent\.|Stopped:/.test(page.$("log").textContent)
    || page.$("error").textContent);
  for (let i = 0; i < 5 && /Stopped:/.test(page.$("log").textContent.split("synthetic lost reply").pop()
    + (page.$("retry").hidden ? "" : "Stopped:")); i += 1) {
    await page.$("retry").onclick();
  }
  console.log(`--- progress ---\n${page.$("log").textContent}\n${page.$("error").textContent}`);
  const state = JSON.parse(storage.get("agentworks.launch"));
  if (!state.done || !state.done.send) throw new Error("The task was not sent");

  await page.$("renew").onclick();
  page = await approve(page);
  await until("the renewal", () => /Renewed\./.test(page.$("log").textContent) || page.$("error").textContent);
  if (page.$("error").textContent) throw new Error(page.$("error").textContent);
  await page.$("revoke").onclick();
  if (!/Access revoked/.test(page.$("log").textContent)) throw new Error(page.$("error").textContent);
  fs.writeFileSync(config.result, JSON.stringify({ session: state.done.session, plan: state.plan,
    bindToken: state.approval.bind_token }));
})().catch((error) => { console.error(error.stack || error.message); process.exit(1); });
