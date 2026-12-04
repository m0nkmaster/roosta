const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

function replaceBundle(source, target, copy = (from, to) => execFileSync("/usr/bin/ditto", [from, to])) {
  const staging = fs.mkdtempSync(path.join(path.dirname(target), ".roosta-install-"));
  const next = path.join(staging, "next.app"), previous = path.join(staging, "previous.app");
  try {
    copy(source, next);
    const executable = path.join(next, "Contents/MacOS/Roosta");
    if (!fs.lstatSync(executable).isFile()) throw new Error("Missing staged Roosta executable");
    fs.accessSync(executable, fs.constants.X_OK);
    if (fs.existsSync(target)) fs.renameSync(target, previous);
    try {
      fs.renameSync(next, target);
    } catch (error) {
      if (fs.existsSync(previous)) fs.renameSync(previous, target);
      throw error;
    }
    fs.rmSync(previous, { recursive: true, force: true });
  } finally {
    // A failed rollback leaves the original bundle in staging for recovery.
    if (!fs.existsSync(previous)) fs.rmSync(staging, { recursive: true, force: true });
  }
}

function install() {
  const root = path.join(__dirname, "..");
  const candidates = [
    path.join(root, "dist", `Roosta-darwin-${process.arch}`, "Roosta.app"),
    path.join(root, "dist", "mac-arm64", "Roosta.app"),
    path.join(root, "dist", "mac", "Roosta.app"),
  ];
  const source = candidates.find((candidate) => fs.existsSync(candidate));

  if (!source) {
    throw new Error("Built Roosta.app was not found");
  }

  const target = "/Applications/Roosta.app";
  replaceBundle(source, target);

  // macOS only delivers banner/sound notifications when a single Launch Services
  // registration owns the bundle id. The build output under dist/ shares the id with
  // the installed copy; leaving it registered gives the notification daemon two apps to
  // choose from and silently downgrades delivery to Notification Centre only. Drop the
  // dist copy, then re-register the installed app as the sole owner.
  const lsregister =
    "/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/" +
    "LaunchServices.framework/Versions/A/Support/lsregister";
  const distDir = path.join(root, "dist");
  try {
    execFileSync(lsregister, ["-u", source], { stdio: "ignore" });
  } catch {
    // Nothing registered at that path is fine.
  }
  fs.rmSync(distDir, { recursive: true, force: true });
  execFileSync(lsregister, ["-f", target], { stdio: "ignore" });

  console.log(`Installed ${target}`);
}

if (require.main === module) install();
module.exports = { replaceBundle };
