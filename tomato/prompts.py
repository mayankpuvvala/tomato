"""Versioned prompt templates with a production pointer."""
import re

_VAR = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")


class PromptError(ValueError):
    pass


def render(messages, variables):
    def fill(match):
        name = match.group(1)
        if name not in variables:
            raise PromptError(f"missing prompt variable: {name}")
        return str(variables[name])
    return [{**m, "content": _VAR.sub(fill, m["content"])} for m in messages]


async def load(pool, name, version=None):
    row = await pool.fetchrow(
        "SELECT v.version, v.messages FROM prompts p JOIN prompt_versions v ON v.prompt_id = p.id "
        "AND v.version = COALESCE($2::int, p.production_version) WHERE p.name = $1", name, version)
    if not row:
        raise PromptError(f"unknown prompt or version: {name}")
    return row["version"], row["messages"]
