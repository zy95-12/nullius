"""The standard's Where step as the page draws it, for every benchmark on the standard."""
import json
import re
import subprocess
import unittest
from unittest import mock

from ui_tests.builder_support import APP, CompilerCase


class StandardWhere(CompilerCase):
    SIZES = [{"key": "small", "label": "Small", "spec": "2 vCPU, 4 GB", "memory_gb": 4, "why": None},
             {"key": "default", "label": "Default", "spec": "4 vCPU, 8 GB", "memory_gb": 8, "why": None},
             {"key": "large", "label": "Large", "spec": "", "memory_gb": None, "why": "not during the free trial"}]

    def draw(self, docker, edit="", backends=("local", "docker"), boat=None, slots=2, host=None, after="html"):
        """standardWhere and what it calls, cut from the page script, run against the core: {benchmark backend: html};
        ``edit``, JavaScript changing the recipe ``r`` first; ``boat``, why Boat cannot run here; ``after``, what to
        give of each draw in place of its ``html``."""
        page = (APP / "static/builder/command-builder.js").read_text(encoding="utf-8")
        cut = lambda start, end: page[page.index(start):page.index(end, page.index(start))]
        line = lambda name: re.search(r"^  const %s = .*$" % name, page, re.M).group(0) + "\n"
        schema = dict(self.schema, hosts=[], standardHere={"docker": docker, "licences": {}, "host": host or {}, "boat": boat,
                                                           "boatSizes": self.SIZES, "boatSlots": slots})
        program = ("const schema=" + json.dumps(schema) + ";const C=require(" + json.dumps(str(APP / "static/builder/command-builder-core.js")) + ")(schema);\n"
                   + line("esc") + line("button") + line("field") + cut("  const unitsOf = ", "  // the first clause") + line("words")
                   + cut("  const tile = t =>", "  // The grids drawn by the server")
                   + cut("  const consentBox = ", "  async function hostReq(") + cut("  function benchOptions(", "  // Only credentials")
                   + "const out={};for(const b of C.standard().benchmarks)for(const backend of " + json.dumps(list(backends)) + "){"
                   + "const r=C.createStandard(b.key);r.backend=backend;" + edit
                   + "try{const html=standardWhere(r);out[b.key+' '+backend]=" + after + ";}catch(e){out[b.key+' '+backend]=String(e);}}"
                   + "process.stdout.write(JSON.stringify(out));")
        return json.loads(subprocess.run([self.node, "-"], input=program, check=True, capture_output=True, text=True).stdout)

    def test_hosts_or_sandboxes_never_both_and_a_sandbox_is_its_own_isolation(self):
        hosts, boxes = self.draw(None), self.draw(None, backends=("boat",))
        card = lambda html, v: re.search(r'<button [^>]*data-std-machines="%s"[^>]*>' % v, html).group(0)
        for name, html in boxes.items():
            with self.subTest(name):
                self.assertTrue(html.startswith("<div"), html)
                self.assertIn('aria-pressed="true"', card(html, "boat"))
                self.assertIn('aria-pressed="false"', card(html, "hosts"))
                self.assertIn(">Sandboxes</button>", html)
                self.assertNotIn("at once", html)
                self.assertNotIn("data-std-where", html)                       # no host to add to a sandbox run
                self.assertNotIn("data-std-backend", html)                     # nothing to choose: the VM is the sandbox
                self.assertNotIn("not sandboxed", html.lower())
                self.assertIn('class="nb-fixed std-isolation"', html)
                self.assertIn('data-std-boat-size="large" aria-pressed="false" disabled aria-disabled="true" title="Not on this account: not during the free trial"', html)
        for name, html in hosts.items():
            with self.subTest(name):
                self.assertIn('aria-pressed="true"', card(html, "hosts"))
                self.assertIn('data-std-where="local"', html)
                self.assertNotIn("data-std-boat-size", html)
        ordinary = boxes["humaneval boat"]
        self.assertIn("The agent alone in each problem's VM", ordinary)
        self.assertIn("Answers and keys stay on this machine", ordinary)
        self.assertIn('class="std-boat-card"', ordinary)
        self.assertIn('class="std-boat-card off"', self.draw(None, backends=("boat",), boat="no Boat API key")["gsm8k boat"])
        self.assertIn('src="/static/brand/boat.svg"', ordinary)
        self.assertIn('src="/static/brand/boat-dark.svg"', ordinary)
        self.assertNotIn("shards, merged", ordinary)
        gone = self.draw(None, backends=("boat",), boat="no Boat API key: set it in Settings → Sandbox")["gsm8k boat"]
        self.assertNotIn("disabled", card(gone, "boat"))
        self.assertNotIn("data-std-boat-size", gone)
        self.assertIn('class="nb-inlinebutton std-boat-key" data-href="/settings#sandbox-boat-key">Add API Key</button>', gone)
        missing = self.draw(None, "schema.standardHere.boatKey=true;", backends=("boat",), boat="missing on this machine: ssh")["gsm8k boat"]
        self.assertIn('<span class="nb-error">missing on this machine: ssh</span>', missing)
        self.assertNotIn("std-boat-key", missing)
        self.assertIn('disabled aria-disabled="true" title="missing on this machine: ssh"', card(missing, "boat"))

    def test_a_benchmark_booting_its_own_vms_asks_no_isolation_and_refuses_a_size_too_small_for_its_vm(self):
        for key in ("osworld1", "osworld2"):
            with self.subTest(key):
                hosts = self.draw(None)[key + " local"]
                self.assertNotIn("data-std-backend", hosts)
                label = "OSWorld1" if key == "osworld1" else "OSWorld2"
                self.assertIn("<span>As you, on the machine</span><small>A container that Nullius starts cannot start the tasks' VMs</small>", hosts)
                self.assertIn(f'<span>Each task in its own VM</span><small>VM provider: Docker, used by {label} itself</small>', hosts)
                self.assertEqual(hosts.count("VM provider"), 1)
                boxes = self.draw(None, backends=("boat",))[key + " boat"]
                self.assertNotIn("As you, on the machine", boxes)
                self.assertIn(f'data-std-boat-size="small" aria-pressed="false" disabled aria-disabled="true" title="Too small for {label}&#39;s 4 GB VM"', boxes)
                self.assertIn('data-std-boat-size="default" aria-pressed="true"', boxes)     # the smallest that fits, chosen for it
                self.assertIn("<span>Each task in its own VM</span><small>Docker, inside the task's Boat VM</small>", boxes)
                self.assertNotIn("cannot run in a Boat VM", boxes)
        # Null controls run whole in each VM, including OSWorld2's grader.
        nop = self.draw(None, "r.others=['nop'];", backends=("boat",))
        self.assertNotIn("cannot run in a Boat VM", nop["osworld1 boat"])
        self.assertNotIn("cannot run in a Boat VM", nop["osworld2 boat"])
        # an agent's run still asks the yes to running as you: its process is on the machine, only the desktop in a VM
        agent = self.draw(None, "r.others=[(C.standardOthers(r).find(o=>!o.setup&&!o.control&&!o.why.length)||{key:'original'}).key];")["osworld1 local"]
        self.assertIn("data-std-unsandboxed", agent)
        self.assertNotRegex(agent, r"data-std-unsandboxed[^>]*checked")             # never ticked for the person
        self.assertIn('class="nb-field nb-consent"><span><input type="checkbox" data-field="unsandboxed"', agent)   # its error is said under it
        self.assertIn("<h3>Docker for the tasks&#39; VMs</h3>", agent)               # the requirement under its label
        # a saved container recipe is brought back to the machine: a container cannot start the VMs
        self.assertNotIn("data-std-backend", self.draw(None)["osworld2 docker"])

    def test_a_suite_asks_the_yes_to_running_as_you_only_when_an_agent_is_chosen_as_a_benchmark_does(self):
        std = self.schema["standard"]
        suite = dict(next(b for b in std["benchmarks"] if b["key"] == "gsm8k"), key="a-suite", suite=True)
        pick = "if(r.benchmark==='a-suite')r.others=[C.standardOthers(r).find(o=>!o.setup&&!o.control&&o.kind==='%s').key];"
        with mock.patch.dict(self.schema, standard=dict(std, benchmarks=std["benchmarks"] + [suite])):
            agent, module = (self.draw(None, pick % kind, backends=("local",))["a-suite local"] for kind in ("agent", "module"))
        self.assertIn("data-std-unsandboxed", agent)
        self.assertNotIn("data-std-unsandboxed", module)                    # a Module alone: as a Module benchmark's run

    def test_a_machine_known_to_lack_a_requirement_is_refused_on_the_step_with_what_it_lacks(self):
        lacks = self.draw(None, host={"osworld1": {"docker": ["docker not on PATH"]}})["osworld1 local"]
        self.assertIn("This machine lacks Docker for the tasks&#39; VMs (docker not on PATH)", lacks)
        self.assertEqual(lacks.count("std-hostreq-lacks"), 1)
        for name, html in self.draw(None).items():          # nothing known to be missing: nothing said
            with self.subTest(name):
                self.assertNotIn("std-hostreq-lacks", html)

    def test_every_standard_benchmark_draws_its_where_step_and_says_why_docker_is_not_offered_once(self):
        missing, here = self.draw("docker is not installed"), self.draw(None)
        self.assertEqual(len(missing), 2 * len(self.schema["standard"]["benchmarks"]))
        for name, html in missing.items():
            with self.subTest(name):
                self.assertTrue(html.startswith("<div"), html)                                   # drawn, not a ReferenceError
                if name.split()[0] in ("mypcbench", "osworld1", "osworld2"):     # its units boot VMs on the machine: no container to offer
                    self.assertNotIn("data-std-backend", html)
                    continue
                tile = re.search(r'<button [^>]*data-std-backend="container"[^>]*>', html).group(0)
                self.assertIn('title="Not on this machine: docker is not installed"', tile)
                self.assertEqual(html.count("Not on this machine"), 1)
                offered = re.search(r'<button [^>]*data-std-backend="container"[^>]*>', here[name]).group(0)
                if name.split()[0] == "clawmark":                   # its Original starts the task's containers itself
                    self.assertIn("Docker cannot be provided in a container", offered)
                    continue
                if name.split()[0] == "medagentbench":              # its Original starts a server in Docker, out of a container's reach
                    self.assertIn("Docker for the FHIR server cannot be provided in a container", offered)
                    continue
                if name.split()[0] == "claw-eval":                  # its Original starts the sandbox with the machine's Docker
                    continue
                self.assertNotIn("disabled", offered)

    def test_an_agent_where_every_unit_needs_a_container_runs_in_one(self):
        tile = lambda html, v: re.search(r'<button [^>]*data-std-backend="%s"[^>]*>' % v, html).group(0)
        html = self.draw(None, "r.others=[C.standard().agents[0].key];")["terminal-bench local"]
        self.assertIn('aria-pressed="true"', tile(html, "container"))
        self.assertIn('disabled aria-disabled="true" title="Every task needs a container"', tile(html, "local"))
        self.assertNotIn("recorded as not run", html)
        self.assertNotIn("disabled", tile(self.draw(None, "r.others=['nop'];")["terminal-bench local"], "local"))     # a check runs anywhere

    def test_a_setup_whose_option_needs_what_no_image_installs_is_not_offered_the_container(self):
        tile = lambda html: re.search(r'<button [^>]*data-std-backend="container"[^>]*>', html).group(0)
        gpu = self.draw(None, "r.bench_options={retriever:'flat-contriever-session'};")["longmemeval local"]
        self.assertIn('disabled aria-disabled="true" title="NVIDIA GPU cannot be provided in a container: choose local processes."', tile(gpu))
        self.assertNotIn("disabled", tile(self.draw(None, "r.bench_options={retriever:'flat-contriever-session'};r.others=['nop'];")["longmemeval local"]))     # Review's rule names setups only

    def test_a_container_run_offers_the_network_tiers_and_none_over_a_setup_s_own_scripts(self):
        here = ("schema.standardHere.networkTiers=[{key:'',label:'As granted'},{key:'offline',label:'Offline'},{key:'model',label:'Model only'},"
                "{key:'allowlist',label:'Allowlist'}];schema.standardHere.networkPresets=[{key:'registries',label:'Package registries'}];")
        cards = lambda html, attr: re.findall(r'<button [^>]*data-std-%s="(\w*)" aria-pressed="(\w+)"( disabled)?' % attr, html)
        agent = here + "r.others=[C.standard().agents[0].key];"
        got = self.draw(None, agent + "r.network='allowlist';r.network_allow=['registries'];r.network_hosts='example.com';", backends=("local", "container"))
        html = got["humaneval container"]
        self.assertEqual(cards(html, "network"), [("", "false", ""), ("offline", "false", ""), ("model", "false", ""), ("allowlist", "true", "")])
        self.assertEqual(cards(html, "allow"), [("registries", "true", "")])
        self.assertLess(html.rindex("data-std-network"), html.index("<h3>Allowlist</h3>"))      # its presets under their own head: no more tiers
        self.assertLess(html.index("<h3>Allowlist</h3>"), html.index("data-std-allow"))
        self.assertIn('data-field="network_hosts" type="text" value="example.com"', html)
        # the licence servers are offered where an environment declares one for the agent, and nowhere else
        both = here.replace("];", ",{key:'licences',label:'Licence servers'}];") + "r.others=[C.standard().agents[0].key];r.network='allowlist';"
        self.assertEqual(cards(self.draw(None, both, backends=("container",))["humaneval container"], "allow"), [("registries", "false", "")])
        licensed = both + "C.standardBench(r).environments.lab={needs_secrets:[{name:'LAB',to:'agent',kind:'server'}]};"
        self.assertEqual(cards(self.draw(None, licensed, backends=("container",))["humaneval container"], "allow"),
                         [("registries", "false", ""), ("licences", "false", "")])
        self.assertNotIn("data-std-network", got["humaneval local"])               # held by containers alone
        plain = self.draw(None, agent, backends=("container",))["humaneval container"]
        self.assertEqual(cards(plain, "network")[0], ("", "true", ""))             # as granted, by default
        self.assertNotIn("data-std-allow", plain)
        self.assertNotIn("network_hosts", plain)
        # a benchmark whose units boot VMs has no container to hold a tier: one chosen before goes with it
        vms = self.draw(None, "r.network='allowlist';r.network_allow=['registries'];r.network_hosts='example.com';", backends=("container",),
                        after="[r.backend,r.network,r.network_allow,r.network_hosts]")["osworld1 container"]
        self.assertEqual(vms, ["local", None, None, None])
        own = self.draw(None, here + "r.network='model';", backends=("container",))["humaneval container"]     # its Original setup
        self.assertEqual(cards(own, "network")[1:], [(t, "false", " disabled") for t in ("offline", "model", "allowlist")])
        # a saved recipe keeps its tier
        kept = self.js("const r=C.fromJSON(JSON.stringify({...C.createStandard('humaneval'),backend:'container',network:'allowlist',"
                       "network_allow:['registries'],network_hosts:'example.com'}));process.stdout.write(JSON.stringify([r.network,r.network_allow,r.network_hosts]));")
        self.assertEqual(kept, ["allowlist", ["registries"], "example.com"])
        # a preset no card shows could never be taken off: it goes as the recipe is read, and the page says so
        presets = [{"key": "registries", "label": "Package registries"}, {"key": "licences", "label": "Licence servers"}]
        read = self.js("const notes=[],r=C.fromJSON(JSON.stringify({...C.createStandard('humaneval'),backend:'container',network:'allowlist',"
                       "network_allow:['teleport','registries','licences','registries']}),notes);process.stdout.write(JSON.stringify([r.network_allow,notes]));",
                       dict(self.schema, standardHere={"networkPresets": presets}))
        self.assertEqual(read, [["registries"], ["Removed teleport, Licence servers: not an allowlist preset of HumanEval."]])

    def test_under_a_network_tier_an_agent_s_web_tools_are_shown_fixed(self):
        """The Agent step's own options, standardForm cut from the page script and its other helpers stubbed: what the
        run sets under a tier (no proxy holds a provider's own search) is no choice there."""
        page = (APP / "static/builder/command-builder.js").read_text(encoding="utf-8")
        cut = lambda start, end: page[page.index(start):page.index(end, page.index(start))]
        line = lambda name: re.search(r"^  const %s = .*$" % name, page, re.M).group(0) + "\n"
        schema = dict(self.schema, standardHere={"networkAgentOptions": {"web_tools": "off"}})
        program = ("const schema=" + json.dumps(schema) + ";const C=require(" + json.dumps(str(APP / "static/builder/command-builder-core.js")) + ")(schema);\n"
                   + "const S=C.STEP;let step=S.agent;const benchOptions=()=>'',controlChips=()=>'',icon=()=>'',note=()=>'',tile=()=>'',"
                     "participantWays=(rec,o)=>o.ways,settingsTabs=tabs=>tabs.map(t=>t[2]).join('');\n"
                   + line("esc") + line("words") + line("fixed") + cut("  const unitsOf = ", "  // the first clause")
                   + cut("  function standardForm(", "  function benchLimits(")
                   # the first agent that fits and has both settings, whichever the catalogue holds
                   + "const o=C.standardOthers(C.createStandard('humaneval')).find(o=>!o.why.length&&(o.options||{}).web_tools&&(o.options||{}).reasoning_effort);"
                     "const x=o.options.web_tools,out={said:[x.label,(x.names||{}).off||'off']};"
                     "for(const network of ['','model']){const r=C.createStandard('humaneval');r.others=[o.key];"
                     "r.backend='container';if(network)r.network=network;out[network]=standardForm(r);}process.stdout.write(JSON.stringify(out));")
        got = json.loads(subprocess.run([self.node, "-"], input=program, check=True, capture_output=True, text=True).stdout)
        label, off = got["said"]
        self.assertIn('<select data-std-option="web_tools"', got[""])
        self.assertNotIn('data-std-option="web_tools"', got["model"])
        self.assertIn(f'<span class="ui-field-copy">{label}</span><span class="nb-fixed">{off} (Network)</span>', got["model"])
        self.assertIn('data-std-option="reasoning_effort"', got["model"])                     # its other settings stay its own

    def test_docker_names_the_public_web_proxy_only_for_an_agent_whose_environment_declares_network(self):
        networked = {b["key"] for b in self.schema["standard"]["benchmarks"]
                     if b["family"] == "agent" and any(e.get("network") for e in b["environments"].values())}
        self.assertIn("gaia", networked)
        tip = lambda html: re.search(r'<button [^>]*data-std-backend="container"[^>]*title="([^"]*)"', html).group(1)
        agent, setup = self.draw(None, "r.others=[C.standard().agents[0].key];"), self.draw(None)
        for name, html in agent.items():
            if name.split()[0] in ("mypcbench", "osworld1", "osworld2"):     # no container offered: its units boot VMs on the machine
                continue
            with self.subTest(name):
                proxy = name.split()[0] in networked
                self.assertEqual("public web proxy" in tip(html), proxy)
                self.assertNotIn("public web proxy", tip(setup[name]))         # an Original setup gets no proxy

    def test_machine_requirements_are_compact_and_manual_commands_keep_copy(self):
        html = self.draw(None, host={"osworld2": {"scoring_programs": ["identify not on PATH"]}})["osworld2 local"]
        self.assertIn('data-hostreq-install="local" data-hostreq-name="scoring_programs"', html)
        self.assertIn(">Missing</span>", html)
        self.assertNotIn("Needed by the options", html)
        self.assertNotIn("1 shard", html)
        self.assertIn("<h3>Scoring tools</h3>", html)
        self.assertIn("ImageMagick · FFmpeg · Tesseract", html)
        self.assertIn('<details><summary>Install manually</summary>', html)
        self.assertIn('data-copy-code>Copy</button>', html)
        self.assertIn('data-hostreq-name="scoring_programs"', html)
        self.assertIn('sudo apt-get install', html)

    def test_an_option_shows_its_example_and_a_setup_its_label(self):
        page = (APP / "static/builder/command-builder.js").read_text(encoding="utf-8")
        cut = lambda start, end: page[page.index(start):page.index(end, page.index(start))]
        line = lambda name: re.search(r"^  const %s = .*$" % name, page, re.M).group(0) + "\n"
        schema = dict(self.schema, hosts=[], standardHere={"docker": None, "licences": {}, "host": {"osworld2": {"docker": ["missing"]}}})
        program = ("const schema=" + json.dumps(schema) + ";const C=require(" + json.dumps(str(APP / "static/builder/command-builder-core.js")) + ")(schema);\n"
                   + line("esc") + line("button") + cut("  const tile = t =>", "  // The grids drawn by the server") + cut("  function benchOptions(", "  // Only credentials")
                   + "const out={};for(const k of ['osworld2','gsm8k']){const r=C.createStandard(k);out[k]=benchOptions(r,C.standardBench(r),'shared')+benchOptions(r,C.standardBench(r),'setup')+benchOptions(r,C.standardBench(r));}"
                   + "const r=C.createStandard('osworld2'),b=C.standardBench(r);r.datasets=['offline36'];out.offline=benchOptions(r,b,'dataset');r.datasets=['test_v2'];out.all=benchOptions(r,b,'dataset');"
                   + "process.stdout.write(JSON.stringify(out));")
        html = json.loads(subprocess.run([self.node, "-"], input=program, check=True, capture_output=True, text=True).stdout)
        self.assertIn('title="Disk write limit for each VM. e.g. 16"', html["osworld2"])
        self.assertIn('placeholder="Provider default"', html["gsm8k"])
        self.assertEqual(("Website host suffix" in html["offline"], "Website host suffix" in html["all"]), (False, True))

    def test_an_own_agents_settings_are_in_its_tab_and_the_agent_is_no_option(self):
        page = (APP / "static/builder/command-builder.js").read_text(encoding="utf-8")
        cut = lambda start, end: page[page.index(start):page.index(end, page.index(start))]
        line = lambda name: re.search(r"^  const %s = .*$" % name, page, re.M).group(0) + "\n"
        schema = dict(self.schema, hosts=[], standardHere={"docker": None, "licences": {}, "host": {}})
        program = ("const schema=" + json.dumps(schema) + ";const C=require(" + json.dumps(str(APP / "static/builder/command-builder-core.js")) + ")(schema);\n"
                   + line("esc") + line("button") + cut("  const tile = t =>", "  // The grids drawn by the server") + cut("  function benchOptions(", "  // Only credentials")
                   + "const r=C.createStandard('osworld1'),b=C.standardBench(r);r.others=['osworld1:m3','osworld1:claude'];"
                   + "const own=k=>benchOptions(r,b,'own',C.ownAgentsOf(b).find(a=>a.key===k));"
                   + "process.stdout.write(JSON.stringify({m3:own('osworld1:m3'),claude:own('osworld1:claude'),"
                   + "rest:['shared','setup','yours','where'].map(s=>benchOptions(r,b,s)).join('')}));")
        html = json.loads(subprocess.run([self.node, "-"], input=program, check=True, capture_output=True, text=True).stdout)
        self.assertIn('data-bench-opt="thinking"', html["m3"])
        self.assertEqual(html["claude"], "")
        self.assertNotIn("thinking", html["rest"])
        self.assertNotIn('"agent"', html["rest"])                                  # no agent select: the agents are tiles

    def test_an_options_values_are_radios_whose_one_tab_stop_is_the_first_checked(self):
        """None given, each participant's own default is checked (LoCoMo's Retrieval: none for its own reader, dialog for
        a memory) and the first is the group's one tab stop, where the arrows start; one no longer offered checks none,
        and the first is the tab stop. Small cards and large alike."""
        page = (APP / "static/builder/command-builder.js").read_text(encoding="utf-8")
        cut = lambda start, end: page[page.index(start):page.index(end, page.index(start))]
        line = lambda name: re.search(r"^  const %s = .*$" % name, page, re.M).group(0) + "\n"
        schema = dict(self.schema, hosts=[], standardHere={"docker": None, "licences": {}, "host": {"locomo": {"cuda_gpu": ["no GPU"]}}})
        program = ("const schema=" + json.dumps(schema) + ";const C=require(" + json.dumps(str(APP / "static/builder/command-builder-core.js")) + ")(schema);\n"
                   + line("esc") + line("button") + cut("  const tile = t =>", "  // The grids drawn by the server") + cut("  function benchOptions(", "  // Only credentials")
                   + "const r=C.createStandard('locomo'),b=C.standardBench(r),memory=C.standardOthers(r).find(o=>!o.setup&&!o.control&&!o.why.length).key;"
                   + "const drawn=(others,given,scope='shared')=>{r.others=others;r.bench_options=given;return benchOptions(r,b,scope);};"
                   + "process.stdout.write(JSON.stringify([drawn(['original',memory],{}),drawn(['original',memory],{retrieval:'summary'}),"
                   + "drawn([memory],{retrieval:'none'}),drawn(['original'],{retrieval:'dialog'},'setup')]));")
        both, given, gone, large = json.loads(subprocess.run([self.node, "-"], input=program, check=True, capture_output=True, text=True).stdout)
        radios = lambda html, option="retrieval": [(a["data-bench-val"], a["aria-checked"], a["tabindex"])
                                                   for a in (dict(re.findall(r'([\w-]+)="([^"]*)"', t)) for t in re.findall(r"<button ([^>]*)>", html))
                                                   if a.get("data-bench-opt") == option and a.get("role") == "radio"]
        self.assertEqual(radios(both), [("none", "true", "0"), ("dialog", "true", "-1"), ("observation", "false", "-1"), ("summary", "false", "-1")])
        self.assertEqual(radios(given), [("none", "false", "-1"), ("dialog", "false", "-1"), ("observation", "false", "-1"), ("summary", "true", "0")])
        self.assertEqual(radios(gone), [("dialog", "false", "0"), ("observation", "false", "-1"), ("summary", "false", "-1")])   # none: its own reader's alone
        self.assertIn('std-optgrid" role="radiogroup"', large)                              # a GPU this machine lacks: large cards
        self.assertEqual(radios(large, "retriever"), [("dragon", "true", "0"), ("dpr", "false", "-1")])


if __name__ == "__main__":
    unittest.main()
