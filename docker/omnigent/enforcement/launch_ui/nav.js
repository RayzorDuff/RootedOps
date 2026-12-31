// A way into the worker launch page from the Omnigent web application (RootedOps #368).
"use strict";
(() => {
  const link = document.createElement("a");
  link.href = "/agentworks/launch";
  link.textContent = "Start a worker";
  link.id = "agentworks-start";
  link.style.cssText = "position:fixed;right:1rem;bottom:1rem;z-index:2147483000;padding:.45rem .8rem;" +
    "border:1px solid #888;border-radius:999px;background:Canvas;color:CanvasText;font:14px system-ui,sans-serif;" +
    "text-decoration:none;opacity:.92";
  document.body.append(link);
})();
