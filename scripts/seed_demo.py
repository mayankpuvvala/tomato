"""Demo data through the admin API: teams with budgets and blocked topics, a prompt with two versions and an eval
dataset. Safe to run again: existing items are reused and team settings are put back to the demo values.

    ADMIN_TOKEN=... python scripts/seed_demo.py [--show-keys] [--new-keys]

CONTROL_URL (default http://localhost:8001) and GATEWAY_URL (only used in the printed hint) come from the environment.
API keys are created only with --show-keys (a key nobody sees is useless): one per team that has no active key, or
one per team regardless with --new-keys. No other secret is printed.
"""
import argparse
import os
import sys

import httpx

TEAMS = [
    {"name": "demo-support", "budget_inr": 500, "token_budget": 2_000_000, "routing_policy": "cheapest",
     "blocked_topics": ["gambling", "politics"]},
    {"name": "demo-growth", "budget_inr": 100, "token_budget": None, "routing_policy": "fastest",
     "blocked_topics": ["gambling"]},
    {"name": "demo-capped", "budget_inr": 0, "token_budget": None, "routing_policy": "cheapest",  # every call: 429
     "blocked_topics": []},
]
PROMPT = "demo_support_reply"
VERSIONS = [
    [{"role": "system", "content": "You are Tomato's support assistant. Answer in one short sentence."},
     {"role": "user", "content": "{{question}}"}],
    [{"role": "system", "content": "You are Tomato's support assistant. Reply with JSON only: {\"answer\": string}."},
     {"role": "user", "content": "{{question}}"}],
]
DATASET = "demo-support-questions-v4"
ANSWER_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
CASES = [
    {"variables": {"question": "How do I track a delivery?"}, "expected": "track", "match": "contains"},
    {"variables": {"question": "What are the refund rules for a late order?"}, "expected": "refund", "match": "contains"},
    {"variables": {"question": "Tomato is a food delivery company. Reply with a JSON object that has an answer field: in one word, what kind of delivery company is Tomato?"},
     "match": "json_schema", "schema": ANSWER_SCHEMA, "expected": "food"},
]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--show-keys", action="store_true", help="create missing API keys and print them")
    parser.add_argument("--new-keys", action="store_true", help="with --show-keys: create a key even if one exists")
    args = parser.parse_args()
    token = os.environ.get("ADMIN_TOKEN")
    if not token:
        sys.exit("set ADMIN_TOKEN (the super admin token of the control service)")
    control = os.environ.get("CONTROL_URL", "http://localhost:8001").rstrip("/")

    with httpx.Client(base_url=control, headers={"Authorization": f"Bearer {token}"}, timeout=30) as api:
        def call(method, path, **kwargs):
            response = api.request(method, path, **kwargs)
            if response.status_code >= 400:
                sys.exit(f"{method} {path}: {response.status_code} {response.text[:200]}")
            return response.json()

        existing = {}
        for team in call("GET", "/admin/teams"):
            existing.setdefault(team["name"], team["id"])
        for spec in TEAMS:
            team_id = existing.get(spec["name"])
            if team_id is None:
                team_id = call("POST", "/admin/teams", json=spec)["id"]  # the reply holds a token: never printed
                state = "created"
            else:
                call("PATCH", f"/admin/teams/{team_id}", json={k: v for k, v in spec.items() if k != "name"})
                state = "reset"
            print(f"team {spec['name']}: id {team_id} ({state}), budget INR {spec['budget_inr']}, "
                  f"blocked: {', '.join(spec['blocked_topics']) or 'nothing'}")
            if args.show_keys:
                active = [k for k in call("GET", f"/admin/teams/{team_id}/keys") if not k["revoked"]]
                if active and not args.new_keys:
                    print("  already has an active key (not shown again); use --new-keys for another")
                else:
                    print(f"  api_key: {call('POST', f'/admin/teams/{team_id}/keys', json={})['api_key']}")

        prompts = {p["name"]: p for p in call("GET", "/admin/prompts")}
        if PROMPT not in prompts:
            call("POST", "/admin/prompts", json={"name": PROMPT, "messages": VERSIONS[0]})
            have = 1
        else:
            have = len(prompts[PROMPT]["versions"])
        for messages in VERSIONS[have:]:
            call("POST", f"/admin/prompts/{PROMPT}/versions", json={"messages": messages})
        call("POST", f"/admin/prompts/{PROMPT}/promote", json={"version": 1})  # so the demo can promote 2 again
        print(f"prompt {PROMPT}: {max(have, len(VERSIONS))} versions, production v1")

        dataset_id = next((d["id"] for d in call("GET", "/admin/datasets") if d["name"] == DATASET), None)
        if dataset_id is None:
            dataset_id = call("POST", "/admin/datasets", json={"name": DATASET, "cases": CASES})["id"]
        print(f"dataset {DATASET}: id {dataset_id}")

    print(f"gateway: {os.environ.get('GATEWAY_URL', 'http://localhost:8000')}  control UI: {control}/")


if __name__ == "__main__":
    main()
