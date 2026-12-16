// Kilo's CLI as a Nullius run starts it, one turn a run (agent.json, start.command and start.resume):
//   node cli.mjs KILO MCP_FILE [FLAG...] -- PROMPT
// `kilo run --format json FLAG... -- PROMPT`. The session's MCP servers, the JSON file Nullius writes, become Kilo's
// own `mcp` configuration, local servers given inline in KILO_CONFIG_CONTENT, the shape its ACP mode adds them in.
// Its events go to the log (stderr); its last message, the turn's answer as over ACP (a tool call or another
// message ends one), to stdout.
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";

const [kilo, mcpFile, ...rest] = process.argv.slice(2);
const servers = JSON.parse(readFileSync(mcpFile, "utf8")).mcpServers || {};
const mcp = Object.fromEntries(Object.entries(servers).map(([name, s]) =>
  [name, { type: "local", command: [s.command, ...(s.args || [])], environment: s.env || {} }]));
const child = spawn(kilo, ["run", "--format", "json", ...rest], {
  stdio: ["ignore", "pipe", "inherit"],
  env: { ...process.env, KILO_CONFIG_CONTENT: JSON.stringify({ mcp }) },
});
let message, parts = new Map();
createInterface({ input: child.stdout }).on("line", (line) => {
  process.stderr.write(line + "\n");
  try {
    const e = JSON.parse(line);
    if (e.type === "text" && e.part) {
      if (e.part.messageID !== message) [message, parts] = [e.part.messageID, new Map()];
      parts.set(e.part.id, e.part.text || "");
    } else if (e.type === "tool_use") [message, parts] = [undefined, new Map()];
  } catch {}
});
child.on("close", (code) => {
  process.stdout.write([...parts.values()].join(""));
  process.exit(code ?? 1);
});
