import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { ASSETS } from "./helpers.js";

test("narrow windows use compact single-column spacing and wide layout stays", () => {
  const css = readFileSync(join(ASSETS, "app.css"), "utf8");
  assert.equal(css.includes("@media (max-width: 47.99rem)"), true);
  assert.equal(css.includes("@media (min-width: 48rem)"), true);
  assert.equal(css.includes("@media (min-width: 72rem)"), true);
  assert.equal(css.includes("grid-template-columns: repeat(2, minmax(0, 1fr));"), true);
  assert.equal(css.includes("grid-template-columns: repeat(3, minmax(0, 1fr));"), true);

  const compactAt = css.indexOf("@media (max-width: 47.99rem)");
  const wideAt = css.indexOf("@media (min-width: 48rem)");
  assert.equal(compactAt >= 0 && wideAt > compactAt, true);
  const compact = css.slice(compactAt, wideAt);
  assert.equal(compact.includes("grid-template-columns: 1fr"), true);
  assert.equal(compact.includes("padding: 0.7rem"), true);
  assert.equal(compact.includes("gap: 0.6rem"), true);
});
