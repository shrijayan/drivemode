"use strict";
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { installedBin, installerCommand } = require("../bin/handsfri.js");

const EXE = process.platform === "win32" ? "handsfri.exe" : "handsfri";

test("finds handsfri in uv's bin directory", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "handsfri-"));
  fs.writeFileSync(path.join(dir, EXE), "");
  assert.strictEqual(installedBin(dir), path.join(dir, EXE));
});

test("reports not installed when the binary is missing", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "handsfri-"));
  assert.strictEqual(installedBin(dir), null);
});

test("reports not installed when uv is missing", () => {
  assert.strictEqual(installedBin(null), null);
});

test("installer is the bundled script for this platform", () => {
  const [, args] = installerCommand();
  const expected = process.platform === "win32" ? "install.ps1" : "install.sh";
  assert.strictEqual(path.basename(args[args.length - 1]), expected);
});
