"""Getting started: what the checklist says is done comes from what this
machine can check, a sub-task nothing on disk records is left to the
browser's visits, and nothing in it asks for a run or a key."""
from __future__ import annotations

import os
import re
import tempfile
import unittest

from nullius import onboarding


def url_for(endpoint, **args):
    return "/" + endpoint + ("?" + "&".join(f"{k}={v}" for k, v in args.items()) if args else "")


class Facts(unittest.TestCase):
    def test_each_fact_is_read_from_its_own_source(self):
        f = onboarding.facts({}, [], False)
        self.assertEqual(f, dict.fromkeys(["provider", "control_run", "judged"], False))
        f = onboarding.facts({"OPENROUTER_API_KEY": "sk-or-1"}, [{"agent": "oracle"}, {"agent": "Claude-Code"}], True)
        self.assertTrue(all(f.values()), f)
        self.assertTrue(onboarding.facts({"MODEL_API_URL": "http://box:8000/v1"}, [])["provider"])
        self.assertFalse(onboarding.facts({}, [{"agent": "claude-code"}])["control_run"])     # an agent's run is not the check

    def test_a_judgement_in_either_lane_counts(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(onboarding.any_judged(d))
            os.makedirs(os.path.join(d, "judgements-llm", "job"))
            self.assertFalse(onboarding.any_judged(d))                                         # a folder is not a judgement
            open(os.path.join(d, "judgements-llm", "job", "t.json"), "w").close()
            self.assertTrue(onboarding.any_judged(d))
        self.assertFalse(onboarding.any_judged(None))


class Checklist(unittest.TestCase):
    def test_a_fact_settles_a_sub_task_and_a_visit_is_left_open(self):
        sections = onboarding.checklist({"provider": True}, url_for)
        subs = {x["id"]: x for s in sections for x in s["subs"]}
        self.assertIs(subs["provider"]["done"], True)
        self.assertIs(subs["check"]["done"], False)
        self.assertIsNone(subs["job"]["done"])                       # nothing on disk records it: the browser's visit does
        self.assertEqual(subs["provider"]["url"], "/settings_page#providers")  # a sub-task can be done on another page than its section's
        for x in subs.values():
            self.assertTrue(x["target"] and all(len(t) == 2 for t in x["target"]), x["id"])
            self.assertTrue(("done" in x) and (x["done"] is not None or x["visit"]), x["id"])

    def test_it_can_be_finished_without_a_run_or_a_key(self):
        """What a fact settles - a key set, a run on disk, a judgement - is optional."""
        for x in (x for s in onboarding.SECTIONS for x in s["subs"] if "fact" in x):
            self.assertTrue(x.get("optional"), x["id"])

    def test_the_free_check_opens_the_builder_on_the_two_controls_and_one_task(self):
        subs = {x["id"]: x for s in onboarding.checklist({}, url_for) for x in s["subs"]}
        self.assertEqual(subs["check"]["url"], "/new_run?others=nop,oracle&limit=1")
        self.assertEqual((subs["check"]["exact"], subs["builder"]["exact"]), (True, False))   # only it needs its address

    def test_the_visit_patterns_match_their_pages_only(self):
        visit = {x["id"]: re.compile(x["visit"]) for s in onboarding.SECTIONS for x in s["subs"] if "visit" in x}
        self.assertTrue(visit["open"].search("/benchmarks/swe-bench-verified"))
        self.assertFalse(visit["open"].search("/benchmarks/new"))
        self.assertTrue(visit["browse"].search("/benchmarks"))
        self.assertTrue(visit["builder"].search("/new-run?others=nop,oracle&limit=1"))
        self.assertFalse(visit["builder"].search("/new-run/benchmarks"))
        self.assertTrue(visit["trial"].search("/trial/job-1/task__abc"))
        self.assertFalse(visit["trial"].search("/trial/job-1/task__abc/conversation"))
        self.assertTrue(visit["compared"].search("/compare?pick=ws:a&pick=ws:b"))
        self.assertFalse(visit["compared"].search("/compare"))


if __name__ == "__main__":
    unittest.main()
