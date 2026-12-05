#!/usr/bin/env node
/**
 * generate-setup-uri.mjs
 *
 * Uses the exact official @vrtmrz/livesync-commonlib bundled with
 * Self-hosted LiveSync 1.0.52 to:
 *   1) Build canonical CouchDB + E2EE settings.json (chmod 600)
 *   2) Encode an official Obsidian Setup URI (obsidian://setuplivesync?settings=...)
 *
 * All secrets are passed via stdin JSON (or read from existing chmod-600 settings.json),
 * never via command-line arguments.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const COMMONLIB_DIR = path.join(
  process.env.HOME || "",
  ".local/src/obsidian-livesync/node_modules/@vrtmrz/livesync-commonlib/dist"
);

const {
  createNewVaultSettings,
  PREFERRED_SETTING_SELF_HOSTED,
} = await import(path.join(COMMONLIB_DIR, "settings.js"));

const {
  encodeTimeBoundSetupURI,
  isTimeBoundSetupURIUsableNow,
} = await import(path.join(COMMONLIB_DIR, "setupUri.js"));

const {
  upsertRemoteConfigurationInPlace,
} = await import(path.join(COMMONLIB_DIR, "remoteConfigurations.js"));

const ID_RECOVERY_PREFIX = "sls-id-v1:";
const ID_RECOVERY_RE = /^sls-id-v1:([0-9a-f]{64})$/u;

function randomSecret() {
  return crypto.randomBytes(24).toString("base64url");
}

function randomHex32() {
  return crypto.randomBytes(32).toString("hex");
}

async function readStdin() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf8");
}

function parseArgs(argv) {
  const opts = { mode: null, fromSettings: null };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--create") {
      opts.mode = "create";
    } else if (argv[i] === "--from-settings") {
      opts.mode = "from-settings";
      opts.fromSettings = argv[++i];
    }
  }
  if (!opts.mode) {
    throw new Error("Usage: generate-setup-uri.mjs --create | --from-settings <settings.json>");
  }
  return opts;
}

function buildCouchSettings(input) {
  const required = ["host", "database", "user", "password", "passphrase"];
  for (const k of required) {
    if (!input[k] || typeof input[k] !== "string" || !input[k].trim()) {
      throw new Error(`Missing required field: ${k}`);
    }
  }

  let idKey;
  if (input.idRecoveryCode) {
    const m = ID_RECOVERY_RE.exec(input.idRecoveryCode.trim());
    if (!m) {
      throw new Error("idRecoveryCode must match sls-id-v1:<64-hex-chars>");
    }
    idKey = m[1];
  } else {
    idKey = randomHex32();
  }

  const settings = createNewVaultSettings();
  Object.assign(settings, PREFERRED_SETTING_SELF_HOSTED, {
    couchDB_URI: input.host.trim(),
    couchDB_USER: input.user.trim(),
    couchDB_PASSWORD: input.password,
    couchDB_DBNAME: input.database.trim(),
    isConfigured: true,
    encrypt: true,
    passphrase: input.passphrase,
    usePathObfuscation: true,
    idDerivationVersion: 1,
    idDerivationKey: idKey,
    liveSync: true,
    batchSave: true,
    periodicReplication: true,
    syncOnStart: true,
    syncOnFileOpen: true,
    syncAfterMerge: true,
    usePluginSync: false,
  });

  upsertRemoteConfigurationInPlace(settings, "couchdb", { activate: true });
  return {
    settings,
    idRecoveryCode: `${ID_RECOVERY_PREFIX}${idKey}`,
  };
}

async function encodeUri(settings, setupPassphrase, uriMode) {
  const mode = uriMode === "persistent" ? "persistent" : "ephemeral";
  const encoded = await encodeTimeBoundSetupURI(settings, setupPassphrase, {
    mode,
    removeProperties: [
      "pluginSyncExtendedSetting",
      "doNotUseFixedRevisionForChunks",
    ],
    skipDefaultValue: true,
  });
  if (!isTimeBoundSetupURIUsableNow(encoded.usableUntil)) {
    throw new Error("Setup URI time window elapsed during generation; retry");
  }
  return {
    setupURI: encoded.uri.trim(),
    usableUntil: encoded.usableUntil,
    uriMode: mode,
  };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const rawStdin = (await readStdin()).trim();
  const input = rawStdin ? JSON.parse(rawStdin) : {};

  let settings;
  let idRecoveryCode = null;

  if (args.mode === "create") {
    const built = buildCouchSettings(input);
    settings = built.settings;
    idRecoveryCode = built.idRecoveryCode;

    if (input.settingsOutPath) {
      const outPath = path.resolve(input.settingsOutPath);
      fs.mkdirSync(path.dirname(outPath), { recursive: true, mode: 0o700 });
      const tmpPath = `${outPath}.${process.pid}.${crypto.randomBytes(4).toString("hex")}.tmp`;
      fs.writeFileSync(tmpPath, JSON.stringify(settings, null, 2) + "\n", { mode: 0o600 });
      fs.chmodSync(tmpPath, 0o600);
      fs.renameSync(tmpPath, outPath);
    }
  } else {
    const settingsPath = path.resolve(args.fromSettings);
    settings = JSON.parse(fs.readFileSync(settingsPath, "utf8"));
    if (settings.idDerivationVersion === 1 && settings.idDerivationKey) {
      idRecoveryCode = `${ID_RECOVERY_PREFIX}${settings.idDerivationKey}`;
    }
  }

  const setupPassphrase =
    input.uriPassphrase && String(input.uriPassphrase).trim()
      ? String(input.uriPassphrase).trim()
      : randomSecret();

  const encoded = await encodeUri(settings, setupPassphrase, input.uriMode || "ephemeral");

  process.stdout.write(
    JSON.stringify({
      setupURI: encoded.setupURI,
      setupPassphrase,
      uriMode: encoded.uriMode,
      usableUntil: encoded.usableUntil,
      idRecoveryCode,
    }) + "\n"
  );
}

main().catch((err) => {
  process.stderr.write(`Error: ${err.message}\n`);
  process.exit(1);
});
