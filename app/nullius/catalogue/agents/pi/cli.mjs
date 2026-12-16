// Pi's CLI as a Nullius run starts it, one turn a run (agent.json, start.command and start.resume):
//   node cli.mjs PI MCP_FILE [--continue] -- PROMPT
// The session's MCP servers, the JSON file Nullius writes, become Pi's own mcp.json in its agent
// directory, the unit's (PI_CODING_AGENT_DIR): Pi takes MCP servers from that file, not from a flag.
// Each env value is escaped so that Pi reads it as written. Then `pi --print`, its final answer on stdout;
// `--continue` is the unit's last session in this directory.
import { spawn } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const [pi, mcpFile, ...rest] = process.argv.slice(2);
const flags = rest.slice(0, rest.indexOf("--"));
const prompt = rest[rest.indexOf("--") + 1];
// Pi resolves "$NAME" and runs a value that starts with "!": "$$" is a literal "$", "$!" a literal "!"
const literal = (v) => String(v).replace(/\$/g, () => "$$").replace(/^!/, () => "$!");
const servers = JSON.parse(readFileSync(mcpFile, "utf8")).mcpServers || {};
const own = Object.fromEntries(Object.entries(servers).map(([name, s]) => [name, {
  command: s.command,
  args: s.args || [],
  env: Object.fromEntries(Object.entries(s.env || {}).map(([k, v]) => [k, literal(v)])),
}]));
const dir = process.env.PI_CODING_AGENT_DIR || join(homedir(), ".pi", "agent");
mkdirSync(dir, { recursive: true });
writeFileSync(join(dir, "mcp.json"), JSON.stringify({ mcpServers: own }, null, 2) + "\n");
const child = spawn(pi, ["--print", ...flags, "--", prompt], { stdio: "inherit" });
child.on("close", (code) => process.exit(code ?? 1));
