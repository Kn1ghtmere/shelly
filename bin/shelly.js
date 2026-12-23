#!/usr/bin/env node

const path = require("node:path");
const { spawnSync } = require("node:child_process");

const versionCheck =
  "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); " +
  "sys.exit(0 if sys.version_info >= (3, 11) else 1)";
const pythonCommands =
  process.platform === "win32"
    ? [
        { command: "py", args: ["-3"] },
        { command: "python", args: [] },
      ]
    : [
        { command: "python3", args: [] },
        { command: "python", args: [] },
      ];

let foundPython = false;
let foundUnsupportedPython = false;
let selectedPython;

for (const candidate of pythonCommands) {
  const result = spawnSync(
    candidate.command,
    [...candidate.args, "-c", versionCheck],
    { encoding: "utf8" },
  );

  if (result.error) {
    if (result.error.code === "ENOENT") {
      continue;
    }

    console.error(`Could not check Python: ${result.error.message}`);
    process.exit(1);
  }

  foundPython = true;
  if (result.status === 0) {
    selectedPython = candidate;
    break;
  }

  if (result.stdout && /^\d+\.\d+/.test(result.stdout.trim())) {
    foundUnsupportedPython = true;
  }
}

if (!selectedPython) {
  if (!foundPython) {
    console.error(
      "Shelly requires Python 3.11 or newer. Install Python and try again.",
    );
  } else if (foundUnsupportedPython) {
    console.error(
      "Shelly requires Python 3.11 or newer. Upgrade Python and try again.",
    );
  } else {
    console.error(
      "Python was found, but its version could not be checked. Ensure Python 3.11 or newer is available.",
    );
  }
  process.exit(1);
}

const packageRoot = path.resolve(__dirname, "..");
const existingPythonPath = process.env.PYTHONPATH;
const env = {
  ...process.env,
  SHELLY_INSTALL_SOURCE: "npm",
  SHELLY_NPM_LAUNCHER_PID: String(process.pid),
  PYTHONPATH: existingPythonPath
    ? `${packageRoot}${path.delimiter}${existingPythonPath}`
    : packageRoot,
};
const result = spawnSync(
  selectedPython.command,
  [...selectedPython.args, "-m", "shelly", ...process.argv.slice(2)],
  { env, stdio: "inherit" },
);

if (result.error) {
  console.error(`Could not start Shelly: ${result.error.message}`);
  process.exit(1);
}

process.exitCode = result.status === null ? 1 : result.status;
