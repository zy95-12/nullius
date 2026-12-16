// Goose's CLI as a Nullius run starts it, one turn a run (agent.json, start.command and start.resume):
//   node cli.mjs GOOSE MCP_FILE new|resume -- PROMPT
// `goose run` with the developer extension, as over ACP; then `goose run --resume`, Goose's own "continue
// the last session", the unit's (each unit has its own home). The prompt goes as --text=PROMPT: after a
// separate --text, one starting with - would be read as a flag. The session's MCP servers, the JSON file
// Nullius writes, become Goose's own `--with-extension "name:ENV=value command args"`, quoted as Goose
// splits it; a resumed session keeps them, and Goose refuses them a second time ("already in use").
// Goose's events (--output-format stream-json) go to the log (stderr); its last message, the turn's
// answer, to stdout: the text after its last tool call, as a turn over ACP ends.
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";

const [goose, mcpFile, way, ...rest] = process.argv.slice(2);
const prompt = rest[rest.indexOf("--") + 1];
const resume = way === "resume";

// One word as Goose reads it back (goose::utils::split_command_args): bare, or in double quotes, or in
// single quotes, which open only at a word's start. An empty word, or one with both quotes, it cannot carry.
function word(w) {
  if (w && !/[\s"']/.test(w)) return w;
  if (w && !w.includes('"')) return `"${w}"`;
  if (w && !w.includes("'")) return `'${w}'`;
  throw new Error(`Goose's --with-extension cannot carry the word ${JSON.stringify(w)}`);
}

// Goose's own key for an extension's name (name_to_key), which prefixes its tools, over ACP too.
const key = (name) => String(name).replace(/\s/g, "").replace(/[^A-Za-z0-9_-]/g, "_").toLowerCase();

function extension(name, s) {
  const k = key(name);
  if (k.length < 2) throw new Error(`Goose's --with-extension takes a name of two characters or more, not ${JSON.stringify(name)}`);
  if (String(s.command).includes("=")) throw new Error(`Goose's --with-extension reads ${JSON.stringify(s.command)} as a variable`);
  const env = Object.entries(s.env || {}).map(([n, v]) => word(`${n}=${v}`));
  return `${k}:` + [...env, word(s.command), ...(s.args || []).map(word)].join(" ");
}

let extensions;
try {
  const servers = resume ? {} : JSON.parse(readFileSync(mcpFile, "utf8")).mcpServers || {};
  extensions = Object.entries(servers).flatMap(([n, s]) => ["--with-extension", extension(n, s)]);
} catch (e) {
  process.stderr.write(`${e.message}\n`);
  process.exit(2);
}
const args = ["run", ...(resume ? ["--resume"] : []), "--with-builtin", "developer", ...extensions,
              "--quiet", "--output-format", "stream-json", `--text=${prompt}`];

let parts = [];
let id = null;
const child = spawn(goose, args, { stdio: ["ignore", "pipe", "inherit"] });
createInterface({ input: child.stdout }).on("line", (line) => {
  process.stderr.write(line + "\n");
  let e;
  try { e = JSON.parse(line); } catch { return; }
  const m = e && e.type === "message" ? e.message : null;
  for (const c of (m && m.content) || []) {
    if (m.role === "assistant" && c.type === "text") {
      if (m.id && id && m.id !== id) parts = [];         // another message
      id = m.id || id;
      parts.push(c.text || "");
    } else if (!["thinking", "redactedThinking", "systemNotification"].includes(c.type)) {
      parts = [];                                        // a tool call, its result: what follows is another message
      id = null;
    }
  }
});
child.on("close", (code) => {
  if (code === 0) process.stdout.write(parts.join(""));
  process.exit(code ?? 1);
});
