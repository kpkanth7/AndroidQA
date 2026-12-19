"""Provide the offline adapter test with the same data as the Worker."""
import json

from qa_agents.decision_cases import generate

if __name__ == "__main__":
    print(json.dumps(generate(), allow_nan=False))
