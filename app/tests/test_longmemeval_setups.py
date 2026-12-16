"""LongMemEval's setups and settings inventory: the paper's pipeline run as
run_generation.sh runs it (original: the paper's readers; model: any, asked
as gpt-4o), its arguments as options, every setting of every evaluation entry
point offered or recorded. The definition checks need nothing installed; the
driver is run against a fake upstream - run_generation.sh's tables, a
run_generation.py and evaluate_qa.py that record how they were called - so
what it passes is checked without a model; the checks against the real
scripts read the upstream under ``STANDARD_DIR`` and are skipped without it."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest

from nullius.standard.contract import definitions
from nullius.standard.requirements import install

BENCH = definitions.get("benchmark", "longmemeval")
DRIVER = os.path.join(BENCH["_here"], "driver.py")


def rows():
    with open(os.path.join(BENCH["_here"], definitions.SETTINGS_FILE)) as f:
        return json.load(f)


class Inventory(unittest.TestCase):
    def test_what_is_offered_is_named(self):
        named = {r["nullius"] for r in rows()}
        for n, o in BENCH["options"].items():
            if "original" in (o.get("setups") or []):
                self.assertIn(f"option:{n}", named)
        for d in BENCH["datasets"]:
            self.assertIn(f"dataset:{d['id']}", named)
        for s in BENCH["setups"]:
            self.assertIn(f"setup:{s}", named)

    def test_generation_limit_validation_and_scope(self):
        for setup in ("original", "model"):
            for length in ("upstream", "1", "4096"):
                vals, bad = definitions.bench_options_of(BENCH, "longmemeval_s", {"gen_length": length}, setup)
                self.assertEqual(bad, [])
                self.assertEqual(vals["gen_length"], length)
            for length in ("0", "-1", "1.5", "", "4096x"):
                _, bad = definitions.bench_options_of(BENCH, "longmemeval_s", {"gen_length": length}, setup)
                self.assertTrue(bad, length)
        vals, _ = definitions.bench_options_of(BENCH, "longmemeval_s", {}, "yours")
        self.assertNotIn("gen_length", vals)

    def test_the_memory_path_keeps_its_meaning(self):
        """Reading is shared; retrieval and separate notes belong to Original."""
        for setup in ("original", "model", "yours"):
            vals, bad = definitions.bench_options_of(BENCH, "longmemeval_s", {"reading": "direct"}, setup)
            self.assertEqual(bad, [])
            self.assertEqual(vals["reading"], "direct")
        self.assertNotIn("reading_method", BENCH["options"])
        vals, bad = definitions.bench_options_of(BENCH, "longmemeval_s", {}, "yours")
        self.assertEqual(bad, [])
        self.assertNotIn("retriever", vals)

def _fake_upstream(root):
    """run_generation.sh's two tables as published, and scripts that record their arguments."""
    def w(p, s):
        os.makedirs(os.path.dirname(os.path.join(root, p)), exist_ok=True)
        with open(os.path.join(root, p), "w") as f:
            f.write(textwrap.dedent(s))
    w("src/generation/run_generation.sh", '''\
        model_zoo["gpt-4o"]="gpt-4o-2024-08-06"
        model_zoo["gpt-4o-mini"]="gpt-4o-mini-2024-07-18"
        if [[ $retriever_alias == "flat-bm25-turn" || $retriever_alias == "flat-contriever-turn" ]]; then
            retriever_type="flat-turn"
        elif [[ $retriever_alias == "flat-bm25-session" || $retriever_alias == "flat-contriever-session" ]]; then
            retriever_type="flat-session"
        elif [[ $retriever_alias == "full-history-turn" ]]; then
            retriever_type="orig-turn"
        elif [[ $retriever_alias == "full-history-session" ]]; then
            retriever_type="orig-session"
        elif [[ $retriever_alias == "no-retrieval" ]]; then
            retriever_type="no-retrieval"
        fi
        if [[ $reading_method == "direct" ]]; then
            reading_flags="--cot false"
        elif [[ $reading_method == "con" ]]; then
            reading_flags="--cot true"
        elif [[ $reading_method == "con-separate" ]]; then
            reading_flags="--cot true --con true"
        fi
        ''')
    w("src/generation/__init__.py", "")
    w("src/evaluation/__init__.py", "")
    w("src/openai.py", "class OpenAI:\n    def __init__(self, **kw): pass\n")
    w("src/generation/run_generation.py", '''\
        import json, sys
        def prepare_prompt(entry, retriever_type, merge_key_expansion_into_value, cot):
            if merge_key_expansion_into_value is None or merge_key_expansion_into_value == 'none':
                if cot:
                    answer_prompt_template = 'cot {} {} {}'
                else:
                    answer_prompt_template = 'direct {} {} {}'
        def main(args):
            gen_length = 500 if not args.cot else 800
        def chat_completions_with_backoff(client, **kw): pass
        if __name__ == '__main__':
            a = sys.argv[1:]
            out = a[a.index('--out_dir') + 1]
            q = json.load(open(a[a.index('--in_file') + 1]))[0]
            with open(out + '/x.json_testlog_top', 'w') as f:
                print(json.dumps({'question_id': q['question_id'], 'hypothesis': json.dumps(a)}), file=f)
        ''')
    w("src/retrieval/run_retrieval.py", '''\
        import json, os, sys
        a = sys.argv[1:]
        q = json.load(open(a[a.index('--in_file') + 1]))[0]
        q['retrieval'] = {'argv': a, 'hf_home': os.environ.get('HF_HOME')}
        open(os.path.join(a[a.index('--out_dir') + 1], 'x_retrievallog_none'), 'w').write(json.dumps(q) + '\\n')
        ''')
    w("src/evaluation/evaluate_qa.py", '''\
        import json, os, sys
        def get_anscheck_prompt(*a, **k): return ''
        def chat_completions_with_backoff(client, **kw): pass
        if __name__ == '__main__':
            hyp = [json.loads(l) for l in open(sys.argv[2])][0]
            hyp['autoeval_label'] = {'model': 'gpt-4o-2024-08-06', 'label': True,
                                     'argv': sys.argv[1:], 'base': os.environ.get('OPENAI_BASE_URL')}
            open(sys.argv[2] + '.eval-results-' + sys.argv[1], 'w').write(json.dumps(hyp) + '\\n')
        ''')


class Driver(unittest.TestCase):
    def run_driver(self, reqs, options, keep=None, questions=None, files=None, entries=None):
        with tempfile.TemporaryDirectory() as tmp:
            t = keep or tmp
            up, ws = os.path.join(t, "up"), os.path.join(t, "ws")
            os.makedirs(ws)
            _fake_upstream(up)
            data = os.path.join(t, "data.json")
            with open(data, "w") as f:
                json.dump(entries if entries is not None else [{"question_id": q, "question_type": t, "question": "Q?", "answer": "A", "question_date": "",
                            "haystack_session_ids": [], "haystack_dates": [], "haystack_sessions": []}
                           for q, t in (questions or [("q1", "multi-session")])], f)
            env = dict(os.environ, NULLIUS_UPSTREAM=up, NULLIUS_DATASET=data,
                       **{"NULLIUS_OPTION_" + k.upper(): v for k, v in options.items()},
                       **{"NULLIUS_FILE_" + k.upper(): v for k, v in (files or {}).items()})
            lines = "".join(json.dumps(r if r["op"] == "units" else dict(r, dir=ws)) + "\n" for r in reqs)
            out = subprocess.run([sys.executable, DRIVER], input=lines, capture_output=True, text=True, env=env, timeout=60)
            return [json.loads(ln) for ln in out.stdout.splitlines()]

    def test_memory_setup_preserves_history_without_grader_fields(self):
        q = {"question_id": "q1", "question_type": "knowledge-update", "question": "Which city?",
             "question_date": "2023/06/01 (Thu) 10:00", "answer": "HIDDEN ANSWER",
             "answer_session_ids": ["s2"], "haystack_session_ids": ["s1", "s2"],
             "haystack_dates": ["2023/01/01 (Sun) 09:00", "2023/05/01 (Mon) 09:00"],
             "haystack_sessions": [[{"role": "user", "content": "I moved to Paris.", "has_answer": True}],
                                   [{"role": "assistant", "content": "You now live in Rome."}]]}
        got = self.run_driver([{"op": "setup", "unit": "q1"}], {}, entries=[q])[0]
        self.assertNotIn("error", got)
        self.assertEqual(got["memory"]["recall"], [{"id": "q1", "question": q["question"], "date": q["question_date"]}])
        sessions = got["memory"]["add"]
        self.assertEqual([s["id"] for s in sessions], q["haystack_session_ids"])
        self.assertEqual([s["date"] for s in sessions], q["haystack_dates"])
        self.assertEqual(sessions[1]["turns"], [{"role": "assistant", "text": "You now live in Rome."}])
        self.assertNotIn("HIDDEN ANSWER", json.dumps(got))
        self.assertNotIn("has_answer", json.dumps(got))
        self.assertNotIn("answer_session_ids", json.dumps(got))

    def test_memory_setup_refuses_lost_sessions_dates_and_speaker_fabrication(self):
        base = {"question_id": "q1", "question_type": "multi-session", "question": "Q?", "answer": "A",
                "question_date": "2023/06/01 (Thu) 10:00", "haystack_session_ids": ["s1", "s2"],
                "haystack_dates": ["2023/01/01 (Sun) 09:00", "2023/05/01 (Mon) 09:00"],
                "haystack_sessions": [[{"role": "user", "content": "first"}],
                                      [{"role": "assistant", "content": "second"}]]}
        changes = [{"haystack_dates": [base["haystack_dates"][0]]}, {"haystack_dates": []},
                   {"haystack_sessions": base["haystack_sessions"][:1]},
                   {"haystack_sessions": [[{"content": "first"}], base["haystack_sessions"][1]]},
                   {"haystack_sessions": [[{"role": "system", "content": "first"}], base["haystack_sessions"][1]]},
                   {"haystack_dates": ["", base["haystack_dates"][1]]}]
        for change in changes:
            with self.subTest(change=change):
                got = self.run_driver([{"op": "setup", "unit": "q1"}], {}, entries=[dict(base, **change)])[0]
                self.assertIn("error", got)
                self.assertIn("invalid history", got["error"])

        # The cleaned upstream has repeated session ids. Preserve every occurrence in order.
        repeated = dict(base, haystack_session_ids=["s1", "s1"])
        got = self.run_driver([{"op": "setup", "unit": "q1"}], {}, entries=[repeated])[0]
        self.assertEqual([s["id"] for s in got["memory"]["add"]], ["s1", "s1"])
        self.assertEqual([s["turns"][0]["text"] for s in got["memory"]["add"]], ["first", "second"])

    def test_describe_gives_question_text_and_respects_the_type_filter(self):
        for kind in ("all", "knowledge-update"):
            with self.subTest(kind=kind):
                got = self.run_driver([{"op": "units", "dataset": "longmemeval_oracle"},
                                       {"op": "describe", "dataset": "longmemeval_oracle"}],
                                      {"question_type": kind}, questions=self.QUESTIONS)
                expected = {qid: {"title": "Q?", "text": "Q?", "categories": {
                    "question_type": category, "abstention": "yes" if qid.endswith("_abs") else "no"}}
                            for qid, category in self.QUESTIONS if kind == "all" or category == kind}
                self.assertEqual(got[1], {"units": expected})
                self.assertEqual(list(got[1]["units"]), got[0]["units"])
        self.assertIs(BENCH["driver"].get("describe"), True)

    def test_the_original_runs_run_generation_as_the_script_does_and_scores_with_evaluate_qa(self):
        judge = {"model": "gpt-4o-2024-08-06", "base_url": "http://judge/v1", "key": "k"}
        got = self.run_driver([
            {"op": "answer", "unit": "q1", "setup": "original", "model": "gpt-4o-mini", "base_url": "http://relay/v1",
             "key": "placeholder", "judge": judge},
            {"op": "score", "unit": "q1", "transcript": [], "answer": "", "judge": judge, "setup": "original"}], {})
        self.assertNotIn("error", got[0], got[0])
        argv = json.loads(got[0]["answer"])
        pairs = dict(zip(argv[::2], argv[1::2]))
        self.assertEqual(pairs["--model_name"], "gpt-4o-mini-2024-07-18")
        self.assertEqual(pairs["--model_alias"], "gpt-4o-mini")
        self.assertEqual(pairs["--retriever_type"], "orig-session")
        self.assertEqual(pairs["--topk_context"], "1000")
        self.assertEqual(pairs["--openai_base_url"], "http://relay/v1")
        self.assertEqual(pairs["--openai_key"], "placeholder")
        self.assertEqual(argv[-2:], ["--cot", "true"])
        self.assertNotIn("--gen_length", argv)
        self.assertTrue(got[1]["passed"], got[1])
        self.assertEqual(got[1]["detail"]["asked_as"], "gpt-4o-2024-08-06")

    def test_explicit_generation_limit_reaches_upstream_and_score_provenance(self):
        judge = {"model": "chosen-judge", "base_url": "http://judge/v1", "key": "k"}
        for setup in ("original", "model"):
            got = self.run_driver([
                {"op": "answer", "unit": "q1", "setup": setup, "model": "gpt-4o",
                 "base_url": "http://relay/v1", "key": "k"},
                {"op": "score", "unit": "q1", "setup": setup, "transcript": [],
                 "answer": "", "judge": judge}], {"gen_length": "4096"})
            self.assertNotIn("error", got[0], got[0])
            argv = json.loads(got[0]["answer"])
            self.assertEqual(argv[-2:], ["--gen_length", "4096"])
            self.assertEqual(got[1]["detail"]["options"]["gen_length"], "4096")
            self.assertEqual(got[1]["detail"]["judge"], "chosen-judge")

    def test_direct_reading_reaches_original_even_with_separate_notes_selected(self):
        got = self.run_driver([{"op": "answer", "unit": "q1", "setup": "original", "model": "gpt-4o",
                                "base_url": "u", "key": "k"}],
                              {"reading": "direct", "separate_notes": "true"})
        argv = json.loads(got[0]["answer"])
        self.assertEqual(argv[-2:], ["--cot", "false"])
        self.assertNotIn("--con", argv)

    def test_the_options_reach_the_scripts_arguments(self):
        got = self.run_driver([{"op": "answer", "unit": "q1", "setup": "model", "model": "gpt-4o", "base_url": "u",
                                "key": "k"}],
                              {"retriever": "full-history-turn", "reading": "con", "separate_notes": "true", "topk": "50",
                               "history_format": "nl", "useronly": "true", "merge_key_expansion": "replace"})
        argv = json.loads(got[0]["answer"])
        pairs = dict(zip(argv[::2], argv[1::2]))
        self.assertEqual((pairs["--retriever_type"], pairs["--topk_context"], pairs["--history_format"], pairs["--useronly"],
                          pairs["--merge_key_expansion_into_value"], pairs["--model_name"]),
                         ("orig-turn", "50", "nl", "true", "replace", "gpt-4o-2024-08-06"))
        self.assertEqual(argv[-4:], ["--cot", "true", "--con", "true"])

    QUESTIONS = [("a1", "temporal-reasoning"), ("k1", "knowledge-update"), ("m1", "multi-session"),
                 ("k2_abs", "knowledge-update"), ("k3", "knowledge-update")]

    def test_a_question_type_keeps_that_types_questions_abstention_included_in_dataset_order(self):
        every = [q for q, _ in self.QUESTIONS]
        for options, units in (({"question_type": "knowledge-update"}, ["k1", "k2_abs", "k3"]),
                               ({}, every), ({"question_type": "all"}, every)):
            with self.subTest(options):
                got = self.run_driver([{"op": "units", "dataset": "longmemeval_oracle"}], options, questions=self.QUESTIONS)
                self.assertEqual(got[0]["units"], units)

    def test_expansions_use_the_exact_cache_member_and_pass_all_join_modes(self):
        import io, tarfile, zipfile
        methods = {"session-summ": "zeroshot", "session-keyphrase": "zeroshot", "session-userfact": "ICL",
                   "turn-keyphrase": "zeroshot", "turn-userfact": "ICL"}
        joins = BENCH["options"]["expansion_join"]["values"]
        for i, (method, suffix) in enumerate(list(methods.items()) + [("session-summ", "zeroshot")]):
            with self.subTest(method=method, join=joins[i]), tempfile.TemporaryDirectory() as tmp:
                member = f"merged_cache_{method}_llama-3.1-8b-instruct_{suffix}.json"
                archive = os.path.join(tmp, "cache.tar.gz")
                with tarfile.open(archive, "w:gz") as tar:
                    for name in ("unrelated.json", member):
                        info = tarfile.TarInfo(name); info.size = 2
                        tar.addfile(info, io.BytesIO(b"{}"))
                tokenizer = os.path.join(tmp, "punkt.zip")
                with zipfile.ZipFile(tokenizer, "w") as archive_zip:
                    for name in ("collocations.tab", "sent_starters.txt", "abbrev_types.txt", "ortho_context.tab"):
                        archive_zip.writestr("punkt_tab/english/" + name, "")
                granularity = method.split("-")[0]
                options = {"retriever": "flat-bm25-" + granularity, granularity + "_expansion": method,
                           "expansion_join": joins[i]}
                vals, bad = definitions.bench_options_of(BENCH, "longmemeval_oracle", options, "model")
                self.assertEqual(bad, [])
                split_summary = method == "session-summ" and joins[i].startswith("split-")
                self.assertEqual(definitions.option_needs(BENCH, vals)["files"],
                                 ["index_expansions", "punkt_tab"] if split_summary else ["index_expansions"])
                got = self.run_driver([{"op": "answer", "unit": "q1", "setup": "model", "model": "gpt-4o",
                                        "base_url": "u", "key": "k"}], options, keep=tmp, files={"index_expansions": archive, "punkt_tab": tokenizer})
                self.assertNotIn("error", got[0], got[0])
                with open(os.path.join(tmp, "ws", "q1.retrieved.json")) as f:
                    argv = json.load(f)[0]["retrieval"]["argv"]
                pairs = dict(zip(argv[::2], argv[1::2]))
                self.assertEqual(pairs["--index_expansion_method"], method)
                self.assertEqual(pairs["--index_expansion_result_join_mode"], joins[i])
                self.assertEqual(pairs["--index_expansion_result_cache"], os.path.join(tmp, "ws", member))
                self.assertFalse(os.path.exists(os.path.join(tmp, "ws", "unrelated.json")))
                self.assertEqual(os.path.isdir(os.path.join(tmp, "ws", "nltk_data")), split_summary)
                inactive = dict(vals, retriever="full-history-session")
                self.assertEqual(definitions.option_needs(BENCH, inactive)["files"], [])

    def test_an_expansion_archive_cannot_supply_a_link_instead_of_its_cache(self):
        import tarfile
        with tempfile.TemporaryDirectory() as tmp:
            archive = os.path.join(tmp, "cache.tar.gz")
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo("merged_cache_session-summ_llama-3.1-8b-instruct_zeroshot.json")
                info.type = tarfile.SYMTYPE; info.linkname = "/outside/cache.json"
                tar.addfile(info)
            got = self.run_driver([{"op": "answer", "unit": "q1", "setup": "model", "model": "gpt-4o",
                                    "base_url": "u", "key": "k"}],
                                  {"retriever": "flat-bm25-session", "session_expansion": "session-summ"},
                                  keep=tmp, files={"index_expansions": archive})
            self.assertIn("not a regular file", got[0]["error"])

    def test_a_dense_retriever_runs_run_retrieval_with_the_repositorys_shared_model_cache(self):
        with tempfile.TemporaryDirectory() as t:
            got = self.run_driver([{"op": "answer", "unit": "q1", "setup": "original", "model": "gpt-4o", "base_url": "u",
                                    "key": "k"}], {"retriever": "flat-contriever-session"}, keep=t)
            self.assertNotIn("error", got[0], got[0])
            with open(os.path.join(t, "ws", "q1.retrieved.json")) as f:
                ran = json.load(f)[0]["retrieval"]
            pairs = dict(zip(ran["argv"][::2], ran["argv"][1::2]))
            cache = os.path.join(t, "up", "model_cache")                    # run_retrieval.sh's, not the question's folder
            self.assertEqual((pairs["--retriever"], pairs["--granularity"], pairs["--cache_dir"], ran["hf_home"]),
                             ("flat-contriever", "session", cache, cache))
            argv = json.loads(got[0]["answer"])
            self.assertEqual(dict(zip(argv[::2], argv[1::2]))["--retriever_type"], "flat-session")


def _upstream():
    return "" if install.ready(install.upstream_dir(BENCH)) else "LongMemEval's upstream is not installed"


@unittest.skipIf(_upstream(), _upstream())
class Scripts(unittest.TestCase):
    def script(self, *p):
        with open(os.path.join(install.upstream_dir(BENCH), *p)) as f:
            return f.read()

    def test_every_flag_of_run_generation_and_run_retrieval_has_a_row(self):
        for path, n in ((("src", "generation", "run_generation.py"), 16), (("src", "retrieval", "run_retrieval.py"), 10)):
            flags = set(re.findall(r"add_argument\('(--[a-z_]+)'", self.script(*path)))
            self.assertEqual(len(flags), n, path)
            recorded = " ".join(r["setting"] for r in rows() if r["entry"] in ("/".join(path), "/".join(path)[:-3] + ".sh"))
            if path[1] == "generation":
                self.assertEqual({f for f in flags if f not in recorded}, set())

    def test_every_offered_value_is_a_script_alias(self):
        sh = self.script("src", "generation", "run_generation.sh")
        for v in BENCH["options"]["retriever"]["values"]:
            self.assertIn(f'$retriever_alias == "{v}"', sh)
        for v in BENCH["options"]["reading"]["values"] + ["con-separate"]:
            self.assertIn(f'$reading_method == "{v}"', sh)
        for m in BENCH["setups"]["original"]["models"]:
            self.assertIn(f'model_zoo["{m}"]="{BENCH["setups"]["original"]["served_as"][m]}"', sh)


if __name__ == "__main__":
    unittest.main()
