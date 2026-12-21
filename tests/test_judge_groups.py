import unittest

from shadowgauge import outcomes


def row(**changes):
    return {
        "started": 1,
        "ended": 2,
        "actor": "mixed",
        "status": "reviewed",
        "actual": "x",
        "alternative": "y",
        "goals": ["one"],
        "route": "delegate",
        "worker_model": "m-a",
        "candidate": {"model": "m-b"},
        "reviews": [
            {
                "status": "paired",
                "verdict": "a",
                "accepted": {"a": True, "b": False},
                "judge": {"model": "m-j"},
                "judge_route": "m-a",
            }
        ],
        **changes,
    }


class JudgeGroups(unittest.TestCase):
    def test_strata_use_reported_models_and_evidence_kinds(self):
        rows = [
            row(file_match="a", parent_vote="b"),
            row(parent_vote="a", worker_model="m-j"),
            row(route="background", worker_model=None, native_model="m-a"),
            row(route=None, candidate={"model": "auto"}),
        ]
        score = outcomes.summary(rows, 3)
        j = score["by_judge"]
        self.assertEqual(j["neither"]["paired"], 1)
        self.assertEqual(j["neither"]["accepted_a"], 1)
        self.assertEqual(j["native_only"]["a"], 1)
        self.assertEqual(j["unknown"]["paired"], 2)
        self.assertEqual(j["both"]["paired"], 0)
        e = score["evidence"]
        self.assertEqual(
            e["readback"], {"paired": 1, "file_match": {"a": 1}, "selection": {"b": 1}}
        )
        self.assertEqual(e["proposal_only"], {"paired": 1, "selection": {"a": 1}})
        self.assertEqual(e["background"], {"paired": 1})
        self.assertEqual(e["unknown"], {"paired": 1})

    def test_artifact_only_never_enters_strata_or_coverage(self):
        score = outcomes.summary([row(artifact_only=True)], 3)
        self.assertEqual(score["coverage"]["all"]["paired"], 0)
        self.assertEqual(score["artifact_only"], {"a": 1})
        self.assertEqual(score["artifact_accepted"], {"a": 1})
        self.assertFalse(any(v["paired"] for v in score["by_judge"].values()))
        self.assertFalse(any(v["paired"] for v in score["evidence"].values()))


if __name__ == "__main__":
    unittest.main()
