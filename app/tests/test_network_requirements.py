"""Connectivity requirements stop incompatible launches, not scored trials; a run's network tier narrows what
its benchmark grants, and is refused where it cannot be held."""
import io
import json
import os
import re
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch
import tempfile
from nullius.standard import cli
from nullius.standard.backends import container
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.requirements import install, network_requirements as net
from nullius.standard.runner import rerun, run
from tests import docker_tier
from tests import test_standard_recipe_served_by as recipes
from tests.test_parse import standard_job

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "standard", "catalogue")


class NetworkRequirements(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(container, "_security", ""))
        self.enterContext(patch.object(container, "DOCKER", "docker"))
        self.bench = {'label': 'Research', 'environments': {'web': {
            'network': {'access': 'public', 'probe': 'https://example.org/'}}}}
        self.agent = {'_kind': 'agent'}

    def test_schema_rejects_missing_unknown_and_credential_fields(self):
        self.assertEqual(definitions._network(self.bench['environments']['web']['network']), [])
        for value in ('public', {}, {'access': 'private', 'probe': 'https://example.org/'},
                      {'access': 'public', 'probe': 'http://example.org/'},
                      {'access': 'public', 'probe': 'https://user:secret@example.org/'},
                      {'access': 'public', 'probe': 'https://example.org/?token=secret'}):
            self.assertTrue(definitions._network(value), value)

    def test_baselines_and_controls_are_not_agent_evaluations(self):
        opener = Mock()
        for kind in ('upstream', 'control', 'module'):
            self.assertEqual(net.check(self.bench, {'_kind': kind}, opener), [])
        opener.assert_not_called()

    def test_local_connectivity_failure_refuses_and_success_has_no_credentials(self):
        opener = Mock(side_effect=OSError('offline'))
        self.assertIn('No tasks were started', net.check(self.bench, self.agent, opener)[0])
        response = Mock();response.__enter__ = Mock(return_value=SimpleNamespace(status=200))
        response.__exit__ = Mock(return_value=False)
        opener = Mock(return_value=response)
        self.assertEqual(net.check(self.bench, self.agent, opener), [])
        request = opener.call_args.args[0]
        self.assertEqual(request.full_url, 'https://example.org/')
        self.assertEqual(set(k.lower() for k in request.headers), {'user-agent'})

    def test_public_proxy_probe_and_agent_share_network_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = container.Unit('j', 'u', tmp, image='base', app='/app', base='https://provider',
                                  key='private-provider-value', network_probe='https://example.org/')
            with patch.object(container, '_docker', return_value=SimpleNamespace(stdout='0', stderr='')) as docker, patch.object(unit, '_wait'):
                unit._online()
                args = docker.call_args_list[-2].args[0]
                self.assertEqual(args[args.index('--network') + 1], unit.names['network'])
                self.assertNotIn('-v', args)
                self.assertNotIn('private-provider-value', str(docker.call_args_list))
                self.assertEqual(docker.call_args_list[-2].kwargs['timeout'], 120)
                self.assertEqual(docker.call_args.args[0], ['wait', unit.names['agent'] + '-network-check'])
                self.assertEqual(docker.call_args.kwargs['timeout'], 30)
                self.assertIn(unit.names['agent'] + '-network-check', unit.started)
                self.assertIn('--label', args)
                self.assertNotIn('--rm', args)
                self.assertEqual(unit.network_env['HTTPS_PROXY'], 'http://agent-egress:3128')
                self.assertIn('relay', unit.network_env['NO_PROXY'])
                argv, env = unit.wrap(['agent'], {}, '/workspace', [])
                self.assertIn('HTTPS_PROXY', argv)
                self.assertEqual(env['HTTPS_PROXY'], unit.network_env['HTTPS_PROXY'])
            offline = container.Unit('j', 'v', tmp, image='base', app='/app', base='https://provider', key='')
            argv, env = offline.wrap(['agent'], {}, '/workspace', [])
            self.assertNotIn('HTTPS_PROXY', env)

    def test_direct_egress_needs_both_the_operator_and_an_unrestricted_web_agent(self):
        probe = "https://example.org/"
        for switch, eligible, url, tier, direct in (
                (None, True, probe, None, False), ("0", True, probe, None, False),
                ("true", True, probe, None, False), ("1", True, None, None, False),
                ("1", False, probe, None, False), ("1", True, probe, [], False),
                ("1", True, probe, ["example.org:443"], False), ("1", True, probe, None, True)):
            with self.subTest(switch=switch, eligible=eligible, url=url, tier=tier), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"NULLIUS_HOME": tmp}), patch.object(container, "_ALLOW", tier), \
                    patch.object(container, "_docker", return_value=SimpleNamespace(stdout="0", stderr="", returncode=0)) as docker:
                os.environ.pop("NULLIUS_ALLOW_DIRECT_EGRESS", None)
                if switch is not None:
                    os.environ["NULLIUS_ALLOW_DIRECT_EGRESS"] = switch
                unit = container.Unit("j", "u", tmp, image="base", app="/app", base="https://provider",
                                      key="fixture", network_probe=url, allow_direct=eligible)
                with patch.object(unit, "_wait"):
                    unit.start()
                argv, env = unit.wrap(["agent"], {}, "/workspace", [])
                unit.stop()
                calls = [c.args[0] for c in docker.call_args_list]
                create = next(a for a in calls if a[:2] == ["network", "create"])
                self.assertEqual("--internal" in create, not direct)
                self.assertIn(["network", "rm", unit.names["network"]], calls)
                self.assertIn(["network", "connect", "--alias", "relay", unit.names["network"], unit.names["relay"]], calls)
                self.assertEqual("HTTPS_PROXY" in env, bool(url) and not direct)
                self.assertNotIn("NULLIUS_ALLOW_DIRECT_EGRESS", env)
                if url:
                    check = next(a for a in calls if a[-1] == probe)
                    self.assertEqual(check[check.index("--network") + 1], argv[argv.index("--network") + 1])
                    self.assertEqual("HTTPS_PROXY" in check, not direct)
                    self.assertEqual(unit.names["agent"] + "-agent-egress" in str(calls), not direct)

    def test_only_the_runs_first_unit_probes_the_proxy_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = container.Unit('j', 'u', tmp, image='base', app='/app', base='https://provider',
                                  key='fixture', network_probe='https://example.org/', probe_now=False)
            with patch.object(container, '_docker', return_value=SimpleNamespace(stdout='0', stderr='')) as docker, patch.object(unit, '_wait'):
                unit._online()
                self.assertEqual(unit.network_env['HTTPS_PROXY'], 'http://agent-egress:3128')     # its proxy, still
                self.assertNotIn(unit.names['agent'] + '-network-check', str(docker.call_args_list))
                docker.return_value = SimpleNamespace(stdout='{"event": "refused"}\n', stderr='', returncode=0)
                unit.stop()                                                                       # what that proxy said is kept
            self.assertIn(['logs', unit.names['agent'] + '-agent-egress'], [c.args[0] for c in docker.call_args_list])
            with open(os.path.join(tmp, 'egress.log')) as f:
                self.assertIn('refused', f.read())
        from nullius.standard.runner import run
        r = run.Run.__new__(run.Run)
        self.assertEqual([r.first_probe() for _ in range(3)], [True, False, False])

    def test_probe_start_timeout_names_the_check_and_removes_its_container(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {'NULLIUS_HOME': os.path.join(tmp, 'profile')}):     # start() writes the relay's key file
            unit = container.Unit('j', 'u', tmp, image='base', app='/app', base='https://provider',
                                  key='fixture', network_probe='https://example.org/')
            probe = unit.names['agent'] + '-network-check'
            def docker(args, **kwargs):
                if args[0] == 'run' and probe in args:
                    raise container.Unavailable('docker run did not answer in 120 s')
                return SimpleNamespace(stdout='0', stderr='', returncode=0)
            with patch.object(container, '_docker', side_effect=docker) as calls, patch.object(unit, '_wait'):
                with self.assertRaisesRegex(container.Unavailable, 'public HTTPS connectivity check'):
                    unit.start()
                self.assertIn(['rm', '-f', probe], [c.args[0] for c in calls.call_args_list])
                self.assertEqual(unit.started, [])

    def test_probe_nonzero_exit_is_not_treated_as_connectivity(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = container.Unit('j', 'u', tmp, image='base', app='/app', base='https://provider',
                                  key='fixture', network_probe='https://example.org/')
            def docker(args, **kwargs):
                if args[0] == 'wait':
                    return SimpleNamespace(stdout='1', stderr='')
                if args[0] == 'logs':
                    return SimpleNamespace(stdout='', stderr='HTTP Error 403: Forbidden')
                return SimpleNamespace(stdout='', stderr='')
            with patch.object(container, '_docker', side_effect=docker), patch.object(unit, '_wait'):
                with self.assertRaisesRegex(container.Unavailable, 'public HTTPS connectivity check: HTTP Error 403'):
                    unit._online()

    def test_environment_validator_checks_network_declaration(self):
        e = {'web': {'summary': 'Web', 'dockerfile': 'Dockerfile', 'network': 'public'}}
        self.assertTrue(any('.network:' in p for p in definitions._environments(e, None)))
        e['web']['network'] = self.bench['environments']['web']['network']
        self.assertEqual(definitions._environments(e, None), [])


class ARunsTier(unittest.TestCase):
    """``run --network``: what a tier reads as, lets through and narrows, and where a run refuses it."""
    def setUp(self):
        self.addCleanup(container.allow, None)
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())

    def test_a_tier_reads_or_says_what_is_wrong(self):
        self.assertIsNone(net.tier(None))
        self.assertEqual(net.tier("model"), {"tier": "model"})
        self.assertEqual(net.tier("allowlist", ["PyPI.org", "pypi.org", "registries", "*.example.org:8443"]),
                         {"tier": "allowlist", "allow": ["registries", "*.example.org:8443", "pypi.org"]})
        # one order however they were given: two shards of one launch record the same tier
        self.assertEqual(net.tier("allowlist", ["*.example.org:8443", "registries", "pypi.org"])["allow"], ["registries", "*.example.org:8443", "pypi.org"])
        self.assertEqual(net.tier("allowlist", ["example.xn--p1ai", "xn--bcher-kva.de"])["allow"], ["example.xn--p1ai", "xn--bcher-kva.de"])
        unread = ("localhost", "*.com", "example.com:0", "example.com:65536", "example.com:", "example.com:0443", "example.com:\u00b2",
                  "example.com:\uff14\uff14\uff13", "example.com:" + "9" * 5000,       # no port a proxy compares
                  "a." * 130 + "example.com")                                           # no name a proxy takes: past 253 characters
        mistaken = {"10.0.0.1": "a name, not an address", "8.8.8.8:443": "a name, not an address", "[::1]:443": "a name, not an address",
                    "https://example.com/simple": "a host, not a URL", "pypi.org,example.com": "one entry each",
                    "example.com.": "a name with no dot after it", "b\u00fccher.de": "a name in its xn-- form"}
        shown = lambda x: re.escape(x if len(x) <= 60 else x[:60] + "\u2026")            # an entry of any length, said by its start
        for name, allow, said in ((None, ["pypi.org"], "--network allowlist lets through"), ("open", (), "one of offline, model, allowlist"),
                                  ("model", ["pypi.org"], "not model"), ("allowlist", (), "name what it lets through"),
                                  (["model"], (), "a tier's name"), ("model", "pypi.org", "a list of entries"),     # a record that is no tier
                                  *[("allowlist", [x], f"^--allow {shown(x)}: HOST") for x in unread],
                                  *[("allowlist", [x], f"^--allow {shown(x)}: {why}: HOST") for x, why in mistaken.items()],
                                  # more names than a proxy's one argument holds: said before any unit, never an OS error in each
                                  ("allowlist", [f"host-{i:04d}.packages.example.org" for i in range(1701)], "^--allow 1701 entries are more than a proxy takes")):
            with self.subTest(name=name, allow=allow), self.assertRaisesRegex(ValueError, said):
                net.tier(name, allow)
        self.assertEqual(len(net.tier("allowlist", [f"h{i}.example.org" for i in range(1000)])["allow"]), 1000)

    def test_what_a_tier_lets_through_and_narrows(self):
        self.assertIsNone(net.allowed(None))                                    # no tier: any public address
        self.assertEqual(net.allowed({"tier": "model"}), [])                    # the proxy still starts, and refuses
        policy = net.tier("allowlist", ["example.com", "*.example.org:8443", "licences"])
        self.assertEqual(net.allowed(policy), ["*.example.org:8443", "example.com:80", "example.com:443"])
        self.assertIn("pypi.org:443", net.allowed(net.tier("allowlist", ["registries"])))
        self.assertEqual([net.keeps_licences(x) for x in (None, {"tier": "offline"}, policy)], [True, False, True])
        had = {"check": True, "web": True, "licence": True, "internet": False}
        self.assertEqual(net.narrowed(None, had), [])
        self.assertEqual(net.narrowed({"tier": "model"}, had), ["licence", "web", "check"])        # in a unit's order
        self.assertEqual(net.narrowed(policy, had), ["web", "check"])                               # its licence server kept
        self.assertEqual([net.named(x) for x in (None, {"tier": "offline"}, policy)],
                         ["", "Offline", "Allowlist: Licence servers, *.example.org:8443, example.com"])

    def test_an_offline_run_s_endpoint_is_on_this_machine_or_a_private_network(self):
        def at(*addresses):
            return lambda host, port: [(None, None, None, "", (a, 0)) for a in addresses]

        def unknown(host, port):
            raise OSError("no such host")
        self.assertIsNone(net.outside("http://127.0.0.1:9/v1"))
        self.assertIsNone(net.outside("http://model.internal:8000/v1", at("10.0.0.7", "fd00::7", "fe80::1%eth0")))
        self.assertEqual(net.outside("https://api.example.com/v1", at("10.0.0.7", "93.184.216.34")),
                         "api.example.com is a public address (93.184.216.34)")
        self.assertEqual(net.outside("https://api.example.com/v1", unknown), "api.example.com does not resolve")
        self.assertEqual(net.outside("http://224.0.0.1:8000/v1"), "224.0.0.1 is a multicast address (224.0.0.1)")
        for url in ("http://[::1/v1", "http://[zz]/v1"):                        # no address to call: said, never a traceback
            self.assertEqual(net.outside(url), f"{url} is not an endpoint")
        self.assertEqual(net.outside("http://user:word@[::1/v1"), "[::1/v1 is not an endpoint")       # never a URL's user or password
        # an IPv6 address standing for an IPv4 one (mapped, 6to4, Teredo) leads where that one does
        for address, public in (("::ffff:8.8.8.8", True), ("2002:808:808::1", True), ("2001:0:808:808::f7f7:f7f7", True),
                                ("::ffff:10.0.0.7", False), ("2002:a00:7::1", False)):
            self.assertEqual(net.outside("https://api.example.com/v1", at(address)) is not None, public, address)

    def test_a_run_refuses_a_tier_it_does_not_hold_before_any_unit(self):
        bench, agent, original = {"label": "Research"}, {"_kind": "agent", "label": "Fake"}, {"_kind": "upstream", "label": "Research original"}
        for kw, other, network, said in (
                ({"unsandboxed": True}, agent, {"tier": "model"}, "--network model: only containers are on a network Nullius holds"),
                ({"backend": "container"}, original, {"tier": "offline"}, "--network offline: Research original runs Research's own scripts"),
                ({"backend": "container"}, agent, {"tier": "open"}, "one of offline, model, allowlist"),
                ({"backend": "container"}, agent, {"tier": "allowlist", "allow": ["10.0.0.1"]}, "--allow 10.0.0.1: a name, not an address")):
            with self.subTest(network=network, other=other["label"]), self.assertRaisesRegex(run.Refused, said):
                run.Run(bench, other, model="m", provider="custom", env={}, jobs_root=self.tmp, network=network, **kw)
        # the agent's computer is a VM its driver starts on the machine: no container's network, so on local
        # processes too the way out it names is the one that works, never a backend it then refuses
        desk = {"label": "Desk", "options": {"provider": {"step": "where", "needs": {"vm": {"vm": {"memory_gb": 4}}}}}}
        for kw in ({"backend": "container"}, {"unsandboxed": True}):
            with self.assertRaisesRegex(run.Refused, "--network model: Desk starts each unit's VM on the machine.*run it without --network"):
                run.Run(desk, agent, model="m", provider="custom", env={}, jobs_root=self.tmp, network={"tier": "model"}, **kw)

    def test_a_run_s_tier_reaches_every_proxy_and_an_offline_run_calls_no_public_endpoint(self):
        self.addCleanup(setattr, install, "HOME", install.HOME)
        install.HOME = os.path.join(self.tmp, "home")
        self.addCleanup(container.cap, {})
        b, a = definitions.get("benchmark", "fakebench", ROOT), definitions.get("agent", "fake", ROOT)

        def make(url, **kw):
            return run.Run(b, a, model="m", provider="custom", env={"MODEL_API_URL": url}, backend="container", jobs_root=self.tmp, **kw)

        def proxy():
            return container.egress_argv("img", name="n", job="j")
        with patch.object(container, "unusable", return_value=None):
            r = make("http://127.0.0.1:9/v1", network={"tier": "allowlist", "allow": ["example.com:8443", "licences"]})
            self.assertEqual(r.network, {"tier": "allowlist", "allow": ["licences", "example.com:8443"]})
            self.assertEqual(proxy()[-2:], ["--allow", "example.com:8443"])
            make("http://127.0.0.1:9/v1", network={"tier": "offline"})
            self.assertEqual(proxy()[-2:], ["--allow", ""])                     # it starts, to say what it refused
            with self.assertRaisesRegex(run.Refused, r"--network offline: custom's endpoint, 8\.8\.8\.8 is a public address"):
                make("http://8.8.8.8/v1", network={"tier": "offline"})
            self.assertIsNone(make("http://8.8.8.8/v1", network={"tier": "model"}).network.get("allow"))
            # what no proxy holds, a search the agent's provider runs: under a tier its web tools are off, another value refused
            web = dict(a, options={"web_tools": {"values": ["default", "off"], "default": "default"}})
            ran = lambda **kw: run.Run(b, web, model="m", provider="custom", env={"MODEL_API_URL": "http://127.0.0.1:9/v1"},
                                       backend="container", jobs_root=self.tmp, **kw)
            with self.assertRaisesRegex(run.Refused, "--network model runs every agent with web_tools=off, not default"):
                ran(network={"tier": "model"}, options={"web_tools": "default"})
            self.assertEqual([ran(network=t).options for t in ({"tier": "allowlist", "allow": ["example.com"]}, None)],
                             [{"web_tools": "off"}, {"web_tools": "default"}])
            self.assertIsNone(make("http://8.8.8.8/v1").network)                # the next run, with no tier: as before
            self.assertNotIn("--allow", proxy())

    def test_a_proxy_whose_record_the_engine_cannot_give_says_it_is_lost(self):
        """Never the engine's own words in its place: they would read as a unit that asked nothing."""
        lost = json.dumps({"event": "lost"}) + "\n"
        gone = SimpleNamespace(stdout="", stderr="Error response from daemon: No such container: n-egress\n", returncode=1)
        kept = SimpleNamespace(stdout='{"event": "listening", "port": 3128}\n', stderr="", returncode=0)
        for answer, said in ((gone, lost), (container.Unavailable("docker logs did not answer in 30 s"), lost), (kept, kept.stdout)):
            with patch.object(container, "_docker", side_effect=[answer]):
                self.assertEqual(container.proxy_said("n-egress"), said)

    def test_a_trial_records_what_the_tier_narrowed_and_its_unit_starts_without_it(self):
        r = run.Run.__new__(run.Run)
        r.base, r.key, r.model, r.provider, r.key_header = "https://x/v1", "k", "m", "custom", "authorization"
        r.judge_model = r.simulator_model = r.setup_driver = None
        r.backend, r.bench, r.name, r.image = "container", {}, "job", "img"
        r.other = {"_kind": "agent", "prepare": {"run": "true", "network": True}}
        r.licences = {"LICENCE": {"value": "licence.example:27000"}}
        env_def = {"network": {"access": "public", "probe": "https://example.org/"},
                   "needs_secrets": [{"name": "LICENCE", "to": "agent", "kind": "server"}]}
        setup = {"prompt": "p", "internet": True, "verify": {"run": "true", "network": True}}
        made = {}

        class Unit:
            def __init__(self, *args, **kw):
                made.update(kw)

            def start(self):
                return self

            def inside(self, tag):
                return "http://relay/" + tag
        every = ["licence", "preparation", "web", "internet", "check"]
        # no tier last: a run probes once, and its one probe is not spent under a tier
        for tier, narrowed, servers, probed in (({"tier": "model"}, every, [], False),
                                                ({"tier": "allowlist", "allow": ["licences"]}, every[1:], ["licence.example:27000"], False),
                                                (None, None, ["licence.example:27000"], True)):
            with self.subTest(tier=tier):
                r.network = tier
                self.assertEqual(r.narrowed(setup, env_def), tier and {"tier": tier["tier"], "narrowed": narrowed})
                with patch.object(container, "Unit", Unit):
                    r.unit_relay("u0001", os.path.join(self.tmp, "t"), dict(setup), env_def, own=True)
                # its public proxy still starts, unprobed: what it refused is the trial's record
                self.assertEqual((made["servers"], made["network_probe"], made["probe_now"]), (servers, "https://example.org/", probed))
                self.assertFalse(made["allow_direct"])  # a task's own image also runs its checks
                with patch.object(container, "Unit", Unit), patch.object(r, "unit_image", return_value="base"):
                    r.unit_relay("u0002", os.path.join(self.tmp, "t"), dict(setup), env_def)
                self.assertEqual(made["allow_direct"], tier is None)
        r.network, r.other = {"tier": "model"}, {"_kind": "control"}
        self.assertEqual(r.narrowed({"prompt": "p"}, None), {"tier": "model"})                   # nothing granted, nothing narrowed
        own = {"prompt": "p", "verify": {"run": "true", "capture": {"run": "true"}, "in_place": {"run": "true", "network": True}}}
        self.assertEqual(r.narrowed(own, None), {"tier": "model", "narrowed": ["check"]})        # the check's own step asks it

    @unittest.skipIf(docker_tier.why_not(), docker_tier.why_not() or "")
    def test_a_run_under_a_tier_records_it_in_its_job_and_each_trial_and_asks_no_public_access_first(self):
        """The run itself, its engine and its agent stood in: what a reader finds is what the run wrote."""
        b, a = definitions.get("benchmark", "fakebench", ROOT), definitions.get("agent", "fake", ROOT)
        self.enterContext(patch.object(install, "HOME", os.path.join(self.tmp, "installs")))
        for name, answer in (("unusable", None), ("sweep", None), ("present", True), ("base_image", "img"), ("unenforced", {})):
            self.enterContext(patch.object(container, name, return_value=answer))
        for name, answer in (("known_models", None), ("unit_relay", None), ("drive_agent", ("", None, {})), ("benchmark_calls", [])):
            self.enterContext(patch.object(run.Run, name, return_value=answer))
        for tier in ({"tier": "model"}, None):
            with self.subTest(tier=tier), patch.object(net, "check", return_value=[]) as public_access:
                job = run.run(b, a, model="m", provider="custom", env={"MODEL_API_URL": "http://127.0.0.1:1/v1"}, backend="container",
                              jobs_root=os.path.join(self.tmp, "jobs"), name="tier" if tier else "none", limit=1, network=tier, say=lambda s: None)
                records = [os.path.join(job, "config.json")] + [os.path.join(job, t, "result.json") for t in sorted(os.listdir(job))
                                                               if os.path.isfile(os.path.join(job, t, "result.json"))]
                self.assertEqual(len(records), 2)
                for path in records:
                    with open(path) as f:
                        self.assertEqual(json.load(f)["standard"].get("network"), tier, path)
                self.assertEqual(public_access.called, not tier)       # a tier closes the public web: nothing to find reachable

    def test_a_recipe_s_tier_compiles_to_the_run_s_options_or_says_what_to_change(self):
        held = {"backend": "container"}
        out = recipe.compile(recipes.a_recipe(**held, network="allowlist", network_allow=["registries"],
                                              network_hosts="Example.com:8443, *.example.org"), recipes.defs())
        self.assertEqual(out["errors"], [])
        self.assertIn("--backend container --network allowlist --allow registries --allow '*.example.org' --allow example.com:8443 ",
                      out["script"])
        self.assertIn([recipe.STEP["where"], "Network", "Allowlist: Package registries, *.example.org, example.com:8443"], out["review"])
        # an entry reads as the command reads it, a preset in capitals too
        out = recipe.compile(recipes.a_recipe(**held, network="allowlist", network_allow=["Registries", "Example.COM"]), recipes.defs())
        self.assertEqual((out["errors"], "--allow registries --allow example.com " in out["script"]), ([], True))
        # a tier that closes every grant takes no list, whatever the recipe kept of one
        out = recipe.compile(recipes.a_recipe(**held, network="offline", network_allow=["registries"]), recipes.defs())
        self.assertEqual((out["errors"], "--network offline " in out["script"], "--allow" in out["script"]), ([], True, False))
        plain = recipe.compile(recipes.a_recipe(**held), recipes.defs())
        self.assertNotIn("--network", plain["script"])
        self.assertNotIn("Network", [row[1] for row in plain["review"]])
        # an agent's web tools are the tier's to set: the recipe's own word for them is left out, and Review says whose
        web = recipes.defs()
        web["agent"] = [dict(x, options={"web_tools": {"values": ["default", "off"], "default": "default"}}) if x["key"] == "fake" else x
                        for x in web["agent"]]
        out = recipe.compile(recipes.a_recipe(**held, network="model", options={"web_tools": "default"}), web)
        self.assertEqual((out["errors"], "web_tools" in out["script"]), ([], False))
        self.assertIn([recipe.STEP["agent"], "Options", "Web tools off (Network's)"], out["review"])
        self.assertIn("--option web_tools=default ", recipe.compile(recipes.a_recipe(**held, options={"web_tools": "default"}), web)["script"])
        # an offline run on this machine calls no public endpoint: asked of each provider a job calls, where the run reads it
        public = {"openai": "api.openai.com is a public address (93.184.216.34)"}
        offline, judged = {**held, "network": "offline"}, recipes.defs(recipes.judged())
        for kw, defs, calls, said in (
                (offline, recipes.defs(), ["openrouter"], []),
                ({**offline, "judge_provider": "openai"}, judged, ["openrouter", "openai"],
                 ["Offline: OpenAI's endpoint, api.openai.com is a public address (93.184.216.34): choose Model only, or a provider "
                  "on this machine or a private network."]),
                ({**offline, "provider": "openai"}, recipes.defs(), ["openai"], [recipe.STEP["where"]]),
                ({**offline, "other": "nop"}, recipes.defs(recipes.fakebench(controls=recipes.NOP)), [], []),      # a control calls no model
                ({**offline, "where": "me@bench"}, recipes.defs(), [], []),                                         # a host reads its own
                ({**held, "network": "model", "provider": "openai"}, recipes.defs(), [], [])):
            with self.subTest(kw=kw):
                asked = []
                out = recipe.compile(recipes.a_recipe(**kw), defs, endpoint_outside=lambda choice: asked.append(choice) or public.get(choice))
                self.assertEqual(asked, calls)
                self.assertEqual([e["message"] if isinstance(said[0], str) else e["step"] for e in out["errors"]], said)
        own = recipes.fakebench(setups={"original": {"summary": "Its own agent.", "providers": {"openrouter": ""}}})
        for kw, defs, said, field in (
                ({"network": "model"}, recipes.defs(), "held by containers: choose Container.", None),
                ({**held, "network": "open"}, recipes.defs(), "offline, model only or an allowlist", None),
                ({**held, "network": "allowlist"}, recipes.defs(), "choose a preset, or type a host", "network_hosts"),
                # an entry that does not read: the command's own words after --allow, and its start alone when it is long
                ({**held, "network": "allowlist", "network_hosts": "10.0.0.1 example.com"}, recipes.defs(),
                 "Allowlist: 10.0.0.1: a name, not an address: HOST[:PORT]", "network_hosts"),
                ({**held, "network": "allowlist", "network_hosts": "example.com:\u00b2"}, recipes.defs(), "Allowlist: example.com:\u00b2: HOST[:PORT]", "network_hosts"),
                ({**held, "network": "allowlist", "network_hosts": "https://example.com/" + "a" * 3000}, recipes.defs(),
                 "Allowlist: https://example.com/" + "a" * 40 + "\u2026: a host, not a URL", "network_hosts"),
                ({**held, "network": "allowlist", "network_allow": ["teleport"]}, recipes.defs(), "Allowlist: teleport: HOST[:PORT]", "network_hosts"),
                ({**held, "network": ["model"]}, recipes.defs(), "offline, model only or an allowlist", None),
                ({**held, "network": "model", "other": "original", "model_choice": "any"}, recipes.defs(own),
                 "Benchmark pipeline runs Fake bench's own scripts, whose network no tier holds", None)):
            with self.subTest(kw=kw):
                (error,) = recipe.compile(recipes.a_recipe(**kw), defs)["errors"]
                self.assertEqual((error["step"], error.get("field")), (recipe.STEP["where"], field))
                self.assertIn(said, error["message"])

    def test_a_task_run_again_keeps_the_job_s_tier(self):
        tier = {"tier": "allowlist", "allow": ["registries"]}
        job_dir, given = standard_job(self.tmp, "narrow", [1.0], backend="container", network=tier), {}

        def recorded(r, bench, other, **kw):
            given.update(kw)
            raise run.Refused("recorded")
        with patch.object(rerun, "resolve", return_value=({}, {})), patch.object(run.Run, "__init__", recorded), \
                self.assertRaisesRegex(run.Refused, "recorded"):
            rerun.rerun(job_dir, ["t-0"], env={}, say=lambda s: None)
        self.assertEqual((given["backend"], given["network"]), ("container", tier))
        # a record that is no tier is refused: run again with none, the unit would reach what its job closed
        config = os.path.join(job_dir, "config.json")
        with open(config) as f:
            cfg = json.load(f)
        cfg["standard"]["network"] = "model"
        with open(config, "w") as f:
            json.dump(cfg, f)
        with patch.object(rerun, "resolve", return_value=({}, {})), patch.object(run.Run, "__init__", recorded), \
                self.assertRaisesRegex(run.Refused, "records a network tier that does not read"):
            rerun.rerun(job_dir, ["t-0"], env={}, say=lambda s: None)

    def test_the_command_hands_the_run_its_tier_and_refuses_one_that_does_not_read(self):
        given, said = {}, io.StringIO()
        b, o = definitions.get("benchmark", "fakebench", ROOT), definitions.get("agent", "fake", ROOT)
        go = lambda *words: cli.main(["run", "fakebench", "fake", "--model", "m-1", "--from-run", *words])
        with patch.object(cli, "_bench", return_value=b), patch.object(cli, "_other", return_value=o), \
                patch.object(cli, "licences", return_value=(None, None)), patch.object(cli, "_exit_on_term"), \
                patch.object(cli.run, "run_and_report", side_effect=lambda *a, **kw: given.update(kw) or ("job", False)), \
                patch.object(cli.progress, "ECHO", None), redirect_stdout(said):
            go("--backend", "container", "--network", "allowlist", "--allow", "registries", "--allow", "Example.com:8443")
            self.assertEqual(given.pop("network"), {"tier": "allowlist", "allow": ["registries", "example.com:8443"]})
            go()
            self.assertIsNone(given.pop("network"))
            self.assertEqual((go("--allow", "pypi.org"), go("--network", "model", "--allow", "pypi.org"), go("--network", "allowlist")), (2, 2, 2))
        self.assertNotIn("network", given)                                      # no run was started
        self.assertEqual(said.getvalue().count("refused: --"), 3)
