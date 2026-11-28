"""Small prompt helper for the D33 tool-usage instruction."""

from importlib.resources import files


def append_tool_instructions(prompt: str, *, tool_enabled: bool) -> str:
    """Append the versioned catalog-tool directions only when the tool is active.

    With ``tool_enabled=False`` the caller's prompt is returned byte-for-byte
    unchanged. The application remains responsible for evaluating feature flags
    and the final tool list before calling this helper.
    """
    if not isinstance(prompt, str):
        raise TypeError("prompt must be a string")
    if not tool_enabled:
        return prompt
    block = (
        files("semantic_context_engine")
        .joinpath("instructions/semantic_catalog.md")
        .read_text(encoding="utf-8")
    )
    return prompt + ("\n\n" if prompt else "") + block.rstrip("\n")
