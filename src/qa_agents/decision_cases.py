"""Compile fixed Worker requests and all possible one-step results without provider access."""
import json
from types import SimpleNamespace
from copy import deepcopy

from qa_agents import demo_decision as demo, selector_benchmark as choices
from qa_agents.mock_contracts import SCENARIOS


def settings_case(goal, fault, position):
    # Intercept only the SDK call. The Python planner still builds its own menu,
    # validates each reply and verifies the hypothetical settings action.
    requests = []
    answers = []

    def complete(**kwargs):
        requests.append(kwargs)
        labels = kwargs["response_format"]["json_schema"]["schema"]["properties"]["action"]["enum"]
        if not answers:
            answers.extend(labels)
        message = SimpleNamespace(content=json.dumps({"action": answers[len(requests) - 1]}))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    class OfflineClient(demo.LLMClient):
        def __init__(self):
            self.provider, self.model, self.calls = "groq", demo.MODEL, []
            self.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))

    try:
        state = demo.reconstruct(goal, fault, position)
    except ValueError:
        return None
    results = {}
    while not requests or len(requests) < len(answers):
        status, data = demo.evaluate(goal, *deepcopy(state), OfflineClient())
        if status != 200 or not data["accepted"] or requests[-1] != requests[0]:
            raise ValueError("Unverified decision branch")
        del data["latency_ms"], data["model"]
        results[answers[len(requests) - 1]] = data
    return {"request": requests[0], "results": results}


def generate():
    settings = {}
    for scenario, goal in SCENARIOS.items():
        settings[scenario] = []
        for fault in (False, True):
            rows = []
            while len(rows) <= 20:
                case = settings_case(goal, fault, len(rows))
                if case is None:
                    break
                rows.append(case)
            if not 0 < len(rows) <= 20:
                raise ValueError("Invalid decision count")
            settings[scenario].append(rows)
    cart = {}
    for name, options, answer in choices.examples():
        request = dict(model=demo.MODEL, messages=[dict(role="user", content=choices.prompt(options))],
                       max_completion_tokens=96, response_format={"type": "json_object"})
        results = {control: dict(choice=control, outcome=choices.score(answer, control), cost_usd=None)
                   for control in (*choices.IDS, None)}
        cart[name] = dict(request=request, results=results)
    return dict(settings=settings, cart=cart)


if __name__ == "__main__":
    print(json.dumps(generate(), allow_nan=False))
