import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { ASSETS } from "./helpers.js";

function walk(dir) {
  const files = [];
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      files.push(...walk(path));
    } else {
      files.push(path);
    }
  }
  return files;
}

test("dashboard assets have no external URLs, CDN, or HTML injection APIs", () => {
  const files = walk(ASSETS).filter((path) => /\.(html|css|js)$/.test(path));
  assert.equal(files.length > 0, true);
  for (const path of files) {
    const text = readFileSync(path, "utf8");
    assert.equal(text.includes("https://"), false, path);
    assert.equal(text.includes("http://"), false, path);
    assert.equal(/cdn\./i.test(text), false, path);
    assert.equal(text.includes("innerHTML"), false, path);
    assert.equal(text.includes("outerHTML"), false, path);
    assert.equal(text.includes("insertAdjacentHTML"), false, path);
    assert.equal(text.includes("localStorage"), false, path);
    assert.equal(text.includes("sessionStorage"), false, path);
  }
});

test("index.html uses same-origin module script and labelled checkboxes", () => {
  const html = readFileSync(join(ASSETS, "index.html"), "utf8");
  assert.equal(html.includes('type="module"'), true);
  assert.equal(html.includes('src="/assets/app.js"'), true);
  assert.equal(html.includes('for="provider-codex"'), true);
  assert.equal(html.includes("啟用會從本機已登入的 provider 收集資料。"), true);
  assert.equal(html.includes("<script>"), false);
  assert.equal(html.includes('id="settings-panel"'), true);
  assert.equal(html.includes("<details"), true);
  assert.equal(html.includes("<summary>"), true);
  const cardsAt = html.indexOf('id="provider-cards"');
  const settingsAt = html.indexOf('id="settings-panel"');
  const diagnosticAt = html.indexOf('id="save-diagnostic"');
  const bannerAt = html.indexOf('id="usage-banner"');
  assert.equal(cardsAt > 0 && settingsAt > cardsAt, true);
  assert.equal(diagnosticAt > 0 && diagnosticAt < settingsAt, true);
  assert.equal(bannerAt > 0 && bannerAt < settingsAt, true);
});
