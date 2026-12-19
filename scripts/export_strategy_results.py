"""Publish counts and one ambiguity example from the offline v2 replay."""
import json

from qa_agents import cart_pilot_v2 as pilot
from qa_agents.demo import ASSETS


def public_results():
    results = pilot.replay()
    records = [json.loads(line) for line in (pilot.DATA / "decisions.jsonl").read_text().splitlines()]
    cases = pilot.synthetic(pilot.spec(), pilot.ev.inputs()[1])
    examples = []
    for case, record in zip(cases, records):
        if not case["id"].startswith("ambiguous-"):
            continue
        event = pilot.validate(case, record)
        hybrid = pilot.score("hybrid", case, event)
        if hybrid["action"] != "safe_abstention" or hybrid["consulted"] or case["target"] is not None:
            raise ValueError("Review the ambiguity example before publication")
        examples.append(dict(product=case["product"], options=case["options"], choice=event["choice"]))
    models = {row["event"]["served_model"] for row in records}
    if len(models) != 1 or len(examples) != pilot.spec()["rotations"]:
        raise ValueError("Unexpected model or examples")
    return dict(model=models.pop(), examples=examples, rotations=pilot.spec()["rotations"],
                **{name: {key: group[key] for key in ("inputs", "actionable", "defects", "strategies")}
                   for name, group in results.items()})


if __name__ == "__main__":
    (ASSETS / "strategies.json").write_text(json.dumps(public_results(), indent=2) + "\n")
