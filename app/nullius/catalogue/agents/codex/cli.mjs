// Codex's CLI as a Nullius run starts it, one turn a run (agent.json, start.command and start.resume):
//   node cli.mjs CODEX MCP_FILE new|resume -- PROMPT
// `codex exec`, then `codex exec resume` on the session the first turn opened: Codex's own `--last`
// would read the prompt as a session id. The session's MCP servers, the JSON file Nullius writes,
// become Codex's own configuration (-c mcp_servers.NAME...), as codex-acp gives them over ACP.
// Codex's events go to the log (stderr); its last message, the turn's answer, to stdout.
import { spawn } from "node:child_process";
import { existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { createInterface } from "node:readline";

const [codex, mcpFile, way, ...rest] = process.argv.slice(2);
const prompt = rest[rest.indexOf("--") + 1];
const session = join(dirname(mcpFile), "codex-session");
const last = join(dirname(mcpFile), "codex-last-message.txt");
const str = (v) => JSON.stringify(String(v));       // a JSON string is a TOML basic string
const servers = JSON.parse(readFileSync(mcpFile, "utf8")).mcpServers || {};
const config = Object.entries(servers).flatMap(([name, s]) => [
  "-c", `mcp_servers.${name}.command=${str(s.command)}`,
  "-c", `mcp_servers.${name}.args=[${(s.args || []).map(str).join(", ")}]`,
  "-c", `mcp_servers.${name}.env={${Object.entries(s.env || {}).map(([k, v]) => `${str(k)} = ${str(v)}`).join(", ")}}`,
]);
const resume = way === "resume" ? ["resume", readFileSync(session, "utf8").trim()] : [];
rmSync(last, { force: true });
const child = spawn(codex, ["exec", ...resume, "--skip-git-repo-check", "--json", ...config, "-o", last, "--", prompt],
                    { stdio: ["ignore", "pipe", "inherit"] });
createInterface({ input: child.stdout }).on("line", (line) => {
  process.stderr.write(line + "\n");
  try {
    const e = JSON.parse(line);
    if (e.type === "thread.started" && e.thread_id && way !== "resume") writeFileSync(session, e.thread_id);
  } catch {}
});
child.on("close", (code) => {
  if (code === 0 && existsSync(last)) process.stdout.write(readFileSync(last, "utf8"));
  process.exit(code ?? 1);
});
