#!/usr/bin/env node
// Runs the Python handsfri installed by uv; installs it first with the bundled installer.
"use strict";
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const IS_WINDOWS = process.platform === "win32";
const EXE = IS_WINDOWS ? "handsfri.exe" : "handsfri";
const PACKAGE_DIR = path.join(__dirname, "..");

// uv's installer puts uv here but cannot add it to the PATH of a shell that is already open.
function uvCandidates(env = process.env, home = os.homedir()) {
  const uv = IS_WINDOWS ? "uv.exe" : "uv";
  const dirs = [env.UV_INSTALL_DIR, env.XDG_BIN_HOME, path.join(home, ".local", "bin")].filter(Boolean);
  return ["uv", ...dirs.map((dir) => path.join(dir, uv))];
}

function uvBinDir() {
  for (const uv of uvCandidates()) {
    const result = spawnSync(uv, ["tool", "dir", "--bin"], { encoding: "utf8" });
    if (result.status === 0) return result.stdout.trim();
  }
  return null;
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
  const code = run(command, args);
  if (code !== 0 || argv.length === 0) return code;
  const installed = installedBin(uvBinDir());
  if (!installed) {
    console.error("handsfri: the installer finished but handsfri was not found; open a new terminal and retry.");
    return 1;
  }
  return run(installed, argv);
}

module.exports = { installedBin, installerCommand, uvCandidates };

if (require.main === module) process.exit(main(process.argv.slice(2)));
