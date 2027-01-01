import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = join(HERE, "../..");
export const FIXTURES = join(REPO_ROOT, "tests/fixtures");
export const ASSETS = join(REPO_ROOT, "src/agent_meter/assets");

export function loadJson(relativePath) {
  return JSON.parse(readFileSync(join(FIXTURES, relativePath), "utf8"));
}

export function createFakeTime(startMs = 2_000_000_000_000) {
  let now = startMs;
  let nextId = 1;
  const timeouts = new Map();
  const intervals = new Map();

  function soonest() {
    let nextAt = Infinity;
    let kind = null;
    let id = null;
    for (const [timerId, timer] of timeouts) {
      if (timer.at < nextAt) {
        nextAt = timer.at;
        kind = "timeout";
        id = timerId;
      }
    }
    for (const [timerId, timer] of intervals) {
      if (timer.next < nextAt) {
        nextAt = timer.next;
        kind = "interval";
        id = timerId;
      }
    }
    return { nextAt, kind, id };
  }

  return {
    nowMs: () => now,
    setTimeoutFn(fn, ms) {
      const id = nextId;
      nextId += 1;
      timeouts.set(id, { fn, at: now + Number(ms) });
      return id;
    },
    clearTimeoutFn(id) {
      timeouts.delete(id);
    },
    setIntervalFn(fn, ms) {
      const id = nextId;
      nextId += 1;
      intervals.set(id, { fn, ms: Number(ms), next: now + Number(ms) });
      return id;
    },
    clearIntervalFn(id) {
      intervals.delete(id);
    },
    pendingCount() {
      return timeouts.size + intervals.size;
    },
    async flush() {
      for (let i = 0; i < 40; i += 1) {
        await Promise.resolve();
      }
    },
    async advance(ms) {
      const target = now + ms;
      while (true) {
        const upcoming = soonest();
        if (upcoming.id === null || upcoming.nextAt > target) {
          break;
        }
        now = upcoming.nextAt;
        if (upcoming.kind === "timeout") {
          const timer = timeouts.get(upcoming.id);
          timeouts.delete(upcoming.id);
          timer.fn();
        } else {
          const timer = intervals.get(upcoming.id);
          timer.fn();
          timer.next += timer.ms;
        }
        await this.flush();
      }
      now = target;
      await this.flush();
    },
  };
}

export function createMemoryStorage() {
  const data = new Map();
  return {
    data,
    getItem(key) {
      return data.has(key) ? data.get(key) : null;
    },
    setItem(key, value) {
      data.set(String(key), String(value));
    },
    removeItem(key) {
      data.delete(key);
    },
    clear() {
      data.clear();
    },
  };
}

export class FakeNode {
  constructor(tagName, ownerDocument) {
    this.tagName = String(tagName).toUpperCase();
    this.ownerDocument = ownerDocument;
    this.children = [];
    this.parentNode = null;
    this.attributes = {};
    this.className = "";
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.min = 0;
    this.max = 100;
    this.value = 0;
    this.open = false;
    this._text = "";
    this.id = "";
  }

  get firstChild() {
    return this.children[0] ?? null;
  }

  set textContent(value) {
    this._text = value == null ? "" : String(value);
    this.children = [];
  }

  get textContent() {
    if (this.children.length === 0) {
      return this._text;
    }
    return this.children.map((child) => child.textContent).join("");
  }

  set innerHTML(_value) {
    throw new Error("innerHTML is forbidden");
  }

  set outerHTML(_value) {
    throw new Error("outerHTML is forbidden");
  }

  insertAdjacentHTML() {
    throw new Error("insertAdjacentHTML is forbidden");
  }

  get nextSibling() {
    if (!this.parentNode) {
      return null;
    }
    const index = this.parentNode.children.indexOf(this);
    return index >= 0 ? this.parentNode.children[index + 1] ?? null : null;
  }

  insertBefore(node, reference) {
    node.parentNode = this;
    if (!reference) {
      this.children.push(node);
      return node;
    }
    const index = this.children.indexOf(reference);
    if (index < 0) {
      this.children.push(node);
    } else {
      this.children.splice(index, 0, node);
    }
    return node;
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "id") {
      this.id = String(value);
    }
  }

  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
  }

  appendChild(child) {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  removeChild(child) {
    this.children = this.children.filter((item) => item !== child);
    child.parentNode = null;
    return child;
  }

  replaceChildren(...nodes) {
    this.children = [];
    this._text = "";
    for (const node of nodes) {
      this.appendChild(node);
    }
  }
}

export function createFakeDocument() {
  const document = {
    nodesById: new Map(),
    createElement(tag) {
      return new FakeNode(tag, document);
    },
    getElementById(id) {
      return document.nodesById.get(id) ?? null;
    },
    register(id, tag = "div") {
      const node = new FakeNode(tag, document);
      node.id = id;
      node.setAttribute("id", id);
      document.nodesById.set(id, node);
      return node;
    },
  };
  for (const id of [
    "collector-status",
    "usage-banner",
    "save-diagnostic",
    "save-settings",
    "manual-refresh",
    "refresh-status",
    "provider-cards",
    "provider-codex",
    "provider-cursor",
    "provider-claude",
    "settings-panel",
    "hide-accounts",
    "mini-cards",
    "mini-notice",
    "mini-updated",
  ]) {
    document.register(
      id,
      (id.startsWith("provider-") && id !== "provider-cards") || id === "hide-accounts"
        ? "input"
        : id === "settings-panel"
          ? "details"
          : "div",
    );
  }
  document.getElementById("save-settings").tagName = "BUTTON";
  document.getElementById("manual-refresh").tagName = "BUTTON";
  return document;
}

export function createMockApi(handlers) {
  let token = false;
  const calls = [];
  return {
    calls,
    hasToken() {
      return token;
    },
    abortAndReset() {
      token = false;
    },
    async bootstrap() {
      calls.push({ method: "GET", path: "/bootstrap" });
      const result = await handlers.bootstrap();
      token = Boolean(result && result.ok);
      return result;
    },
    async getSettings() {
      calls.push({ method: "GET", path: "/settings" });
      return handlers.getSettings();
    },
    async getHealth() {
      calls.push({ method: "GET", path: "/health" });
      return handlers.getHealth();
    },
    async getUsage() {
      calls.push({ method: "GET", path: "/usage" });
      return handlers.getUsage();
    },
    async getAccounts() {
      calls.push({ method: "GET", path: "/accounts" });
      if (typeof handlers.getAccounts !== "function") {
        return { ok: true, status: 200, body: { schema_version: "1", accounts: {} } };
      }
      return handlers.getAccounts();
    },
    async putSettings(payload) {
      calls.push({ method: "PUT", path: "/settings", payload });
      return handlers.putSettings(payload);
    },
    async postRefresh() {
      calls.push({ method: "POST", path: "/refresh" });
      if (typeof handlers.postRefresh !== "function") {
        return { ok: false, status: 500, body: {} };
      }
      return handlers.postRefresh();
    },
  };
}
