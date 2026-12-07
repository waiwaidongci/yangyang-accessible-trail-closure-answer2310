"""Operator actions for live entrance-questioning sessions.

A session stores only the *recorded* answers, never a cached decision. A
late-arriving correction replaces the recorded answer for its original
question; the next readback rebuilds the candidate set from the original
questions in order and re-judges the entrance. Retrying the same answer while
the operator is still waiting does not increment the question count.
"""

import json

from ..errors import ServiceError
from . import entrance_questions
from .ranger_notices import identifier


def _load(db, session_id):
    row = db.execute("SELECT * FROM question_session WHERE session=?",
                     (session_id,)).fetchone()
    if row is None:
        raise ServiceError(404, "session_missing", f"No session named {session_id}")
    return row


def _save(db, row, asked, answers, count):
    db.execute("""
        UPDATE question_session SET asked=?, answers=?, questions_count=?
        WHERE session=?
    """, (json.dumps(asked), json.dumps(answers), count, row["session"]))


def open_session(db, data):
    session = identifier(data["session"])
    scenario = identifier(data["scenario"])
    # Validate the scenario exists before opening anything.
    model = entrance_questions.load_model(db, scenario)
    if db.execute("SELECT 1 FROM question_session WHERE session=?", (session,)).fetchone():
        raise ServiceError(409, "session_exists", f"Session {session} is already open")
    db.execute("INSERT INTO question_session(session,scenario,asked,answers,questions_count)"
               " VALUES(?,?,?,?,0)",
               (session, scenario, json.dumps([]), json.dumps({})))
    result = model.recommend([], {}, 0)
    return {"session": session, "scenario": scenario, **result}


def _current_view(db, row):
    model = entrance_questions.load_model(db, row["scenario"])
    asked = json.loads(row["asked"])
    answers = json.loads(row["answers"])
    return model.recommend(asked, answers, row["questions_count"])


def next_question(db, data):
    """Read back the question to ask; waiting does not change the count."""
    row = _load(db, identifier(data["session"]))
    return {"session": row["session"], **_current_view(db, row)}


def record_answer(db, data):
    """Record one yes/no answer; a repeated answer is a retry, not a new question."""
    row = _load(db, identifier(data["session"]))
    landmark = identifier(data["landmark"])
    if not isinstance(data.get("visible"), bool):
        raise ValueError("visible must be a boolean answer")
    visible = data["visible"]
    asked = json.loads(row["asked"])
    answers = json.loads(row["answers"])
    count = row["questions_count"]
    if landmark not in asked:
        asked.append(landmark)
        answers[landmark] = visible
        count += 1
        kind = "answered"
    elif answers[landmark] == visible:
        # Same answer again: the reply is being retried while waiting.
        kind = "retried"
    else:
        # A changed value is a late correction: overwrite and re-judge below.
        answers[landmark] = visible
        kind = "corrected"
    _save(db, row, asked, answers, count)
    return {"session": row["session"], "outcome": kind,
            **_view_with(db, row, asked, answers, count)}


def correct_answer(db, data):
    """Apply a late correction for an already recorded question, re-judging once."""
    row = _load(db, identifier(data["session"]))
    landmark = identifier(data["landmark"])
    if not isinstance(data.get("visible"), bool):
        raise ValueError("visible must be a boolean answer")
    asked = json.loads(row["asked"])
    answers = json.loads(row["answers"])
    if landmark not in asked:
        raise ServiceError(409, "question_not_asked",
                           f"Landmark {landmark} was never asked in this session")
    changed = answers.get(landmark) != data["visible"]
    answers[landmark] = data["visible"]
    _save(db, row, asked, answers, row["questions_count"])
    view = _view_with(db, row, asked, answers, row["questions_count"])
    return {"session": row["session"], "corrected": changed, "landmark": landmark, **view}


def _view_with(db, row, asked, answers, count):
    model = entrance_questions.load_model(db, row["scenario"])
    return model.recommend(asked, answers, count)


def session_status(db, data):
    row = _load(db, identifier(data["session"]))
    asked = json.loads(row["asked"])
    answers = json.loads(row["answers"])
    model = entrance_questions.load_model(db, row["scenario"])
    return {"session": row["session"], "scenario": row["scenario"],
            "generation": model.generation, "asked": asked, "answers": answers,
            "questions_count": row["questions_count"],
            **model.recommend(asked, answers, row["questions_count"])}


def close_session(db, data):
    row = _load(db, identifier(data["session"]))
    db.execute("DELETE FROM question_session WHERE session=?", (row["session"],))
    return {"session": row["session"], "closed": True}


def scenario_metrics(db, data):
    """Ask-to-the-end average and maximum question counts for a scenario."""
    model = entrance_questions.load_model(db, identifier(data["scenario"]))
    return {"scenario": model.scenario, "generation": model.generation,
            **model.metrics()}
