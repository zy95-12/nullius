// OpenCode's CLI as a Nullius run starts it, one turn a run (agent.json, start.command and start.resume):
//   node cli.mjs OPENCODE MCP_FILE [FLAG...] -- PROMPT
// `opencode run --format json FLAG...`. The session's MCP servers, the JSON file Nullius writes, become OpenCode's own
// `mcp` configuration, local servers given inline in OPENCODE_CONFIG_CONTENT, the shape its ACP mode adds them in.
// The prompt goes on stdin: `run` wraps a message word holding a space in quotes. Its events go to the log (stderr);
// its last message, the turn's answer as over ACP (a tool call or another message ends one), to stdout.
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";

const [opencode, mcpFile, ...rest] = process.argv.slice(2);
const flags = rest.slice(0, rest.indexOf("--"));
const prompt = rest[rest.indexOf("--") + 1];
const servers = JSON.parse(readFileSync(mcpFile, "utf8")).mcpServers || {};
const mcp = Object.fromEntries(Object.entries(servers).map(([name, s]) =>
  [name, { type: "local", command: [s.command, ...(s.args || [])], environment: s.env || {} }]));
const child = spawn(opencode, ["run", "--format", "json", ...flags], {
  stdio: ["pipe", "pipe", "inherit"],
  env: { ...process.env, OPENCODE_CONFIG_CONTENT: JSON.stringify({ mcp }) },
});
child.stdin.on("error", () => {});                  // it ended without reading it: its exit says why
child.stdin.end(prompt);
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
