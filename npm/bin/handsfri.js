#!/usr/bin/env node
// Runs the Python handsfri installed by uv; installs it first with the bundled installer.
"use strict";
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const IS_WINDOWS = process.platform === "win32";
const EXE = IS_WINDOWS ? "handsfri.exe" : "handsfri";
const PACKAGE_DIR = path.join(__dirname, "..");

function uvBinDir() {
  const result = spawnSync("uv", ["tool", "dir", "--bin"], { encoding: "utf8" });
  return result.status === 0 ? result.stdout.trim() : null;
}

function installedBin(binDir) {
  if (!binDir) return null;
  const bin = path.join(binDir, EXE);
  return fs.existsSync(bin) ? bin : null;
}

function installerCommand() {
  if (IS_WINDOWS) {
    const script = path.join(PACKAGE_DIR, "install.ps1");
    return ["powershell", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script]];
  }
  return ["sh", [path.join(PACKAGE_DIR, "install.sh")]];
}

function run(command, args) {
  const result = spawnSync(command, args, { stdio: "inherit" });
  if (result.error) {
    console.error(`handsfri: could not run ${command}: ${result.error.message}`);
    return 1;
  }
  return result.status ?? 1;
}

function main(argv) {
  const bin = installedBin(uvBinDir());
  if (bin) return run(bin, argv);
  console.error("handsfri is not installed yet; running the installer.");
  const [command, args] = installerCommand();
  return run(command, args);
}

module.exports = { installedBin, installerCommand };

if (require.main === module) process.exit(main(process.argv.slice(2)));
