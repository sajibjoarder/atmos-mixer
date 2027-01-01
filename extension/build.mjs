// Builds the plugin into dist/, including the local token that the helper checks.
import { spawnSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { build } from "esbuild";

const out = process.argv[2] ?? "dist";       // another folder can be given for tests
const token = "../helper/token.txt";
if (!existsSync(token)) writeFileSync(token, randomBytes(24).toString("hex"));
rmSync(out, { recursive: true, force: true });
mkdirSync(out);
cpSync("static", out, { recursive: true });

// Packs the helper's program files. The setup page sends them to the setup program.
const python = (dir) => readdirSync(`../${dir}`).filter((n) => n.endsWith(".py")).map((n) => `${dir}/${n}`);
const files = ["helper/main.py", "helper/native_host.py", "helper/mix.toml", "helper/requirements.txt", ...python("helper/atmos_helper"),
  "atmos-out/build/atmos-out.exe", "extension/extension-id.txt"];
const hash = createHash("sha256");
const pack = mkdtempSync(join(tmpdir(), "atmos-pack-"));
for (const f of files) {
  hash.update(f).update(readFileSync(`../${f}`));
  mkdirSync(dirname(join(pack, f)), { recursive: true });
  cpSync(`../${f}`, join(pack, f));
}
const version = hash.digest("hex").slice(0, 12);     // the plugin offers an update when the installed helper has another one
writeFileSync(join(pack, "build.txt"), version);
const zip = join(pack, "..", `atmos-${version}.zip`);
const packed = spawnSync("C:/Windows/System32/tar.exe", ["-a", "-c", "-f", zip, "-C", pack, "helper", "atmos-out", "extension", "build.txt"]);
if (packed.status) throw new Error(`Packing failed: ${packed.stderr}`);
cpSync(zip, `${out}/helper-files.zip`);
rmSync(zip);
rmSync(pack, { recursive: true });

writeFileSync(`${out}/config.json`, JSON.stringify({ token: readFileSync(token, "utf8").trim(), build: version }));
await build({
  entryPoints: ["background", "content", "offscreen", "popup", "setup", "worklet"].map((n) => `src/${n}.ts`),
  outdir: out, bundle: true, format: "esm", target: "chrome116", logLevel: "info",
});
