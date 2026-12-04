const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { replaceBundle } = require("../scripts/install-mac");

test("copy and swap failures preserve the previous bundle", t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "bundle-"));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  const target = path.join(root, "Roosta.app"), source = path.join(root, "source.app");
  const binary = "Contents/MacOS/Roosta";
  for (const [bundle, content] of [[target, "old"], [source, "new"]]) {
    fs.mkdirSync(path.join(bundle, "Contents/MacOS"), {recursive: true});
    fs.writeFileSync(path.join(bundle, binary), content, {mode: 0o755});
  }
  const installed = () => fs.readFileSync(path.join(target, binary), "utf8");
  assert.throws(() => replaceBundle(source, target, () => {throw Error("disk full");}), /disk full/);
  assert.equal(installed(), "old");
  const rename = fs.renameSync;
  const mock = t.mock.method(fs, "renameSync", (from, to) => {
    if (path.basename(from) === "next.app") throw Error("swap failed");
    rename(from, to);
  });
  const copy = (a, b) => fs.cpSync(a, b, {recursive: true});
  assert.throws(() => replaceBundle(source, target, copy), /swap failed/);
  assert.equal(installed(), "old");
  mock.mock.restore();
  replaceBundle(source, target, copy);
  assert.equal(installed(), "new");
  fs.unlinkSync(path.join(source, binary));
  fs.mkdirSync(path.join(source, binary));
  assert.throws(() => replaceBundle(source, target, copy));
  assert.equal(installed(), "new");
});
