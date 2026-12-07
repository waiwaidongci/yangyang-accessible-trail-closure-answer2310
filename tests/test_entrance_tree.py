import itertools
import unittest

from service.domain.entrance_questions import TreeModel


def model(weights, visibility, landmarks=None):
    if landmarks is None:
        landmarks = sorted({lm for seen in visibility.values() for lm in seen})
    entrances = [
        {"entrance": name, "weight": weight,
         "visible": set(visibility.get(name, ())), "route": f"route-{name}"}
        for name, weight in weights.items()
    ]
    return TreeModel("park", landmarks, entrances)


class OptimalTreeTests(unittest.TestCase):
    def brute_force(self, m):
        """Average and maximum over every fixed landmark ordering."""
        results = []
        entrances = m.entrances
        for order in itertools.permutations(m.landmarks):
            depths = []
            for ent in entrances:
                mask = (1 << len(entrances)) - 1
                depth = 0
                for landmark in order:
                    bit = m._sees[m.landmarks.index(landmark)]
                    yes, no = mask & bit, mask & ~bit
                    if not yes or not no:
                        continue
                    depth += 1
                    mask = yes if landmark in ent["visible"] else no
                    if mask & (mask - 1) == 0:
                        break
                depths.append(depth)
            average = sum(e["weight"] * d for e, d in zip(entrances, depths)) / m.total_weight
            results.append((round(average, 9), max(depths)))
        return min(results)

    def test_single_entrance_needs_no_question(self):
        m = model({"only": 1}, {"only": ["l1"]}, ["l1"])
        self.assertEqual(m.metrics(), {"average": 0.0, "maximum": 0,
                                       "entrances": 1, "landmarks": 1, "total_weight": 1})
        self.assertEqual(m.root["kind"], "entrance")

    def test_weighted_tree_matches_brute_force_optimum(self):
        weights = {"a": 40, "b": 25, "c": 20, "d": 10, "e": 5}
        visibility = {
            "a": ["pond", "tower"],
            "b": ["gate", "pines"],
            "c": ["pond", "pines"],
            "d": ["tower", "gate"],
            "e": ["tower"],
        }
        m = model(weights, visibility)
        expected_average, expected_worst = self.brute_force(m)
        self.assertAlmostEqual(m.metrics()["average"], expected_average)
        self.assertEqual(m.metrics()["maximum"], expected_worst)

    def test_popular_entrance_is_reached_faster_than_rare_one(self):
        weights = {"popular": 80, "rare-a": 10, "rare-b": 10}
        visibility = {"popular": ["l1"], "rare-a": ["l2"], "rare-b": ["l3"]}
        m = model(weights, visibility)
        root = m.root
        self.assertEqual(root["landmark"], "l1")
        yes = root["yes"]
        self.assertEqual((yes["kind"], yes.get("entrance")), ("entrance", "popular"))

    def test_average_improves_without_worsening_worst_case_is_selected(self):
        # a and b are twins (they end in a hand-off); c is isolated by l1 and
        # d by l2. Both first questions cap the interview at 2 questions, but
        # asking l2 first gives the heavier entrance d a shorter path, so its
        # weighted average is strictly lower at the same worst case.
        weights = {"a": 1, "b": 1, "c": 1, "d": 5}
        visibility = {"a": [], "b": [], "c": ["l1"], "d": ["l2"]}
        m = model(weights, visibility, ["l1", "l2"])
        full = (1 << 4) - 1

        def forced_root(index):
            candidate = model(weights, visibility, ["l1", "l2"])
            yes = full & candidate._sees[index]
            no = full & ~candidate._sees[index]
            yes_node, no_node = candidate._build(yes), candidate._build(no)
            weighted = candidate.total_weight + yes_node["sum"] + no_node["sum"]
            worst = 1 + max(yes_node["worst"], no_node["worst"])
            return weighted, worst

        l1_profile, l2_profile = forced_root(0), forced_root(1)
        self.assertEqual(l1_profile[1], l2_profile[1])  # worst case unchanged
        self.assertGreater(l1_profile[0], l2_profile[0])  # l2 average strictly better
        self.assertEqual(m.root["landmark"], "l2")
        self.assertEqual(m.metrics()["maximum"], l2_profile[1])
        self.assertEqual(m.root["sum"], l2_profile[0])

    def test_landmark_order_breaks_exact_tie(self):
        weights = {"a": 25, "b": 25, "c": 25, "d": 25}
        visibility = {"a": ["l1"], "b": ["l2"], "c": ["l1", "l2"], "d": []}
        m = model(weights, visibility, ["l1", "l2"])
        self.assertEqual(m.root["landmark"], "l1")
        m_reversed = model(weights, visibility, ["l2", "l1"])
        self.assertEqual(m_reversed.root["landmark"], "l2")

    def test_useless_landmark_is_never_chosen(self):
        weights = {"a": 5, "b": 95}
        # Every entrance sees "common"; only "rare" separates them.
        visibility = {"a": ["common", "rare"], "b": ["common"]}
        m = model(weights, visibility, ["common", "rare"])
        self.assertEqual(m.root["landmark"], "rare")

    def test_indistinguishable_entrances_end_in_handoff(self):
        m = model({"upper": 7, "lower": 3},
                  {"upper": ["pond"], "lower": ["pond"]}, ["pond"])
        self.assertEqual(m.root["kind"], "handoff")
        self.assertEqual(m.root["entrances"], ["upper", "lower"])
        self.assertEqual(m.metrics()["maximum"], 0)

    def test_partial_handoff_after_other_entrances_resolved(self):
        # a and b share every answer; c is separable. The tree isolates c then
        # hands off the indistinguishable pair.
        m = model(
            {"a": 40, "b": 40, "c": 20},
            {"a": ["l1"], "b": ["l1"], "c": ["l2"]},
            ["l1", "l2"],
        )
        node = m.node_for(["l2"], {"l2": False})
        self.assertEqual(node["kind"], "handoff")
        self.assertEqual(node["entrances"], ["a", "b"])

    def test_recommend_follows_yes_and_no_branches(self):
        m = model({"a": 60, "b": 40}, {"a": ["l1"], "b": []}, ["l1"])
        yes = m.recommend(["l1"], {"l1": True}, 1)
        no = m.recommend(["l1"], {"l1": False}, 1)
        self.assertEqual((yes["status"], yes["entrance"]), ("identified", "a"))
        self.assertEqual((no["status"], no["entrance"]), ("identified", "b"))
        self.assertEqual(yes["route"], "route-a")

    def test_contradictory_answers_leave_no_candidate(self):
        # Both entrances see l1; answering l1=False is impossible for either,
        # so the candidate set empties and the desk must hand off.
        m = model({"a": 60, "b": 40}, {"a": ["l1"], "b": ["l1", "l2"]},
                  ["l1", "l2"])
        view = m.recommend(["l1"], {"l1": False}, 1)
        self.assertEqual(view["candidates"], [])
        self.assertEqual(view["status"], "handoff")

    def test_memoized_build_visits_only_reachable_subproblems(self):
        # 12 entrances x 10 landmarks: the recursion must stay well below the
        # 2^12 theoretical mask space and finish fast enough for a unit test.
        size = 12
        landmarks = [f"lm{i}" for i in range(10)]
        entrances = [
            {"entrance": f"e{i}", "weight": i + 1,
             "visible": {lm for j, lm in enumerate(landmarks) if (i >> j) & 1},
             "route": f"r{i}"}
            for i in range(size)
        ]
        m = TreeModel("guard", landmarks, entrances)
        self.assertLess(len(m._cache), 2 ** size)
        self.assertEqual(m.metrics()["entrances"], size)
        self.assertGreaterEqual(m.metrics()["maximum"], 1)


if __name__ == "__main__":
    unittest.main()
