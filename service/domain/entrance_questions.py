"""Identify a visitor's entrance from yes/no landmark visibility answers.

Visitors cannot name their entrance. An operator asks whether a landmark is
visible; each answer splits the still-plausible entrances. An optimal binary
decision tree is built once for a scenario and minimizes the weighted average
number of questions, breaking ties on the worst case and then on landmark
order, so popular entrances are reached quickly without letting a rare
entrance drag the interview out.
"""

import json

from ..errors import ServiceError
from .ranger_notices import identifier, integer


MAX_ENTRANCES = 32
MAX_LANDMARKS = 48
MAX_ROUTE = 500


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS entrance_scenario(
            scenario TEXT PRIMARY KEY,
            entrances TEXT NOT NULL,
            landmarks TEXT NOT NULL,
            generation INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS entrance_row(
            scenario TEXT NOT NULL,
            entrance TEXT NOT NULL,
            weight INTEGER NOT NULL CHECK(weight > 0),
            visible TEXT NOT NULL,
            route TEXT NOT NULL,
            PRIMARY KEY(scenario, entrance)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS question_session(
            session TEXT PRIMARY KEY,
            scenario TEXT NOT NULL,
            asked TEXT NOT NULL,
            answers TEXT NOT NULL,
            questions_count INTEGER NOT NULL CHECK(questions_count >= 0),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


def _identifier_list(value, field, limit):
    if not isinstance(value, list) or not value or len(value) > limit:
        raise ValueError(f"{field} must be an array of 1 to {limit} identifiers")
    items = [identifier(item) for item in value]
    if len(set(items)) != len(items):
        raise ValueError(f"{field} contains duplicates")
    return items


def _visibility(value, landmarks, field):
    if not isinstance(value, list):
        raise ValueError(f"{field} must be an array of landmark identifiers")
    items = [identifier(item) for item in value]
    if len(set(items)) != len(items):
        raise ValueError(f"{field} contains duplicates")
    unknown = sorted(set(items) - set(landmarks))
    if unknown:
        raise ValueError(f"Unknown landmark: {unknown[0]}")
    return items


def define_scenario(db, data):
    """Publish an entrance/landmark scenario; each revision replaces it whole."""
    scenario = identifier(data["scenario"])
    landmarks = _identifier_list(data["landmarks"], "landmarks", MAX_LANDMARKS)
    rows = data["entrances"]
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ENTRANCES:
        raise ValueError(f"entrances must be an array of 1 to {MAX_ENTRANCES} objects")
    entrances = []
    seen = set()
    total = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each entrance must be an object")
        entrance = identifier(row["entrance"])
        if entrance in seen:
            raise ValueError(f"duplicate entrance {entrance}")
        seen.add(entrance)
        weight = integer(row["weight"], "weight", 1)
        total += weight
        visible = _visibility(row.get("visible", []), landmarks, "visible")
        route = identifier(row.get("route", f"route-{entrance}"))
        if len(route) > MAX_ROUTE:
            raise ValueError("route identifier is too long")
        entrances.append({"entrance": entrance, "weight": weight,
                          "visible": visible, "route": route})
    if total <= 0:
        raise ValueError("scenario weights must be positive")
    generation = db.execute(
        "SELECT COALESCE(MAX(generation),0)+1 FROM entrance_scenario WHERE scenario=?",
        (scenario,),
    ).fetchone()[0]
    db.execute("DELETE FROM entrance_row WHERE scenario=?", (scenario,))
    for row in entrances:
        db.execute("INSERT INTO entrance_row VALUES(?,?,?,?,?)",
                   (scenario, row["entrance"], row["weight"],
                    json.dumps(row["visible"]), row["route"]))
    db.execute("""
        INSERT INTO entrance_scenario VALUES(?,?,?,?)
        ON CONFLICT(scenario) DO UPDATE SET entrances=excluded.entrances,
          landmarks=excluded.landmarks, generation=excluded.generation
    """, (scenario, json.dumps([row["entrance"] for row in entrances]),
          json.dumps(landmarks), generation))
    return {"scenario": scenario, "generation": generation,
            "entrances": len(entrances), "landmarks": len(landmarks)}


def load_model(db, scenario):
    head = db.execute("SELECT * FROM entrance_scenario WHERE scenario=?",
                      (scenario,)).fetchone()
    if head is None:
        raise ServiceError(404, "scenario_missing", f"No scenario named {scenario}")
    landmarks = json.loads(head["landmarks"])
    rows = db.execute(
        "SELECT * FROM entrance_row WHERE scenario=? ORDER BY entrance",
        (scenario,),
    ).fetchall()
    entrances = []
    for row in rows:
        visible = set(json.loads(row["visible"]))
        entrances.append({"entrance": row["entrance"], "weight": row["weight"],
                          "visible": visible, "route": row["route"]})
    return TreeModel(scenario, landmarks, entrances, head["generation"])


class TreeModel:
    """Weighted optimal binary decision tree over landmark questions."""

    def __init__(self, scenario, landmarks, entrances, generation=1):
        self.scenario = scenario
        self.landmarks = list(landmarks)
        self.entrances = entrances
        self.generation = generation
        self.total_weight = sum(item["weight"] for item in entrances)
        self._cache = {}
        # Bitmap of entrances that see each landmark, in landmark order.
        self._sees = []
        for landmark in self.landmarks:
            mask = 0
            for index, item in enumerate(entrances):
                if landmark in item["visible"]:
                    mask |= 1 << index
            self._sees.append(mask)
        self.root = self._build((1 << len(entrances)) - 1)

    # --- decision tree optimization -------------------------------------

    def _build(self, mask):
        # A landmark already used to reach this group is constant inside the
        # group, so its bit fails the yes/no split below and is never reused.
        # The candidate mask alone therefore identifies the subproblem.
        cached = self._cache.get(mask)
        if cached is not None:
            return cached
        indexes = [index for index in range(len(self.entrances)) if mask & (1 << index)]
        if not indexes:
            # Contradictory answers eliminated every entrance.
            node = {"kind": "handoff", "entrances": [], "weight": 0,
                    "sum": 0, "worst": 0}
            self._cache[mask] = node
            return node
        if len(indexes) == 1:
            node = {"kind": "entrance", "entrance": self.entrances[indexes[0]]["entrance"],
                    "weight": self.entrances[indexes[0]]["weight"],
                    "sum": 0, "worst": 0}
            self._cache[mask] = node
            return node
        group_weight = sum(self.entrances[index]["weight"] for index in indexes)
        best = None
        for landmark_index in range(len(self.landmarks)):
            seen_mask = self._sees[landmark_index]
            yes = mask & seen_mask
            no = mask & ~seen_mask
            # A question that every remaining entrance answers identically
            # cannot separate anyone and must not be asked.
            if not yes or not no:
                continue
            yes_node = self._build(yes)
            no_node = self._build(no)
            weighted = group_weight + yes_node["sum"] + no_node["sum"]
            worst = 1 + max(yes_node["worst"], no_node["worst"])
            candidate = (weighted, worst, landmark_index)
            if best is None or candidate < best:
                best = candidate
        if best is None:
            # No remaining landmark distinguishes this group: hand off.
            node = {"kind": "handoff", "entrances": [self.entrances[index]["entrance"]
                                                     for index in indexes],
                    "weight": group_weight, "sum": 0, "worst": 0}
            self._cache[mask] = node
            return node
        weighted, worst, landmark_index = best
        landmark = self.landmarks[landmark_index]
        yes = mask & self._sees[landmark_index]
        no = mask & ~self._sees[landmark_index]
        node = {"kind": "question", "landmark": landmark,
                "yes": self._build(yes), "no": self._build(no),
                "weight": group_weight, "sum": weighted, "worst": worst}
        self._cache[mask] = node
        return node

    def metrics(self):
        """Average and maximum questions when every branch is asked to the end."""
        average = self.root["sum"] / self.total_weight
        return {"average": round(average, 6), "maximum": self.root["worst"],
                "entrances": len(self.entrances), "landmarks": len(self.landmarks),
                "total_weight": self.total_weight}

    # --- session navigation ---------------------------------------------

    def _apply(self, asked, answers):
        mask = (1 << len(self.entrances)) - 1
        for landmark in asked:
            if landmark not in self.landmarks:
                raise ServiceError(422, "unknown_landmark", f"Unknown landmark {landmark}")
            bit = self._sees[self.landmarks.index(landmark)]
            reply = answers.get(landmark)
            mask = (mask & bit) if reply else (mask & ~bit)
        return mask

    def candidates(self, asked, answers):
        mask = self._apply(asked, answers)
        return [self.entrances[index]["entrance"]
                for index in range(len(self.entrances)) if mask & (1 << index)]

    def node_for(self, asked, answers):
        return self._build(self._apply(asked, answers))

    def recommend(self, asked, answers, count):
        node = self.node_for(asked, answers)
        candidates = self.candidates(asked, answers)
        base = {"scenario": self.scenario, "generation": self.generation,
                "candidates": candidates, "questions_asked": count}
        if node["kind"] == "question":
            return {**base, "status": "ask", "landmark": node["landmark"],
                    "tree": self.metrics()}
        if node["kind"] == "entrance":
            entrance = next(item for item in self.entrances
                            if item["entrance"] == node["entrance"])
            return {**base, "status": "identified", "entrance": entrance["entrance"],
                    "route": entrance["route"], "tree": self.metrics()}
        return {**base, "status": "handoff", "indistinguishable": node["entrances"],
                "tree": self.metrics()}
