"""Creates a refund-agent team and prints its API key. Needs ADMIN_TOKEN and a running control service."""
import os
import sys

import httpx

control = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8001"
headers = {"Authorization": f"Bearer {os.environ['ADMIN_TOKEN']}"}
team = httpx.post(f"{control}/admin/teams", json={"name": "refund-agent"}, headers=headers)
team.raise_for_status()
key = httpx.post(f"{control}/admin/teams/{team.json()['id']}/keys", json={"rpm": 600}, headers=headers)
key.raise_for_status()
print("AGENT_API_KEY=" + key.json()["api_key"])
