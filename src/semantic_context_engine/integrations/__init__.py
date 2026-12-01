"""Optional integrations with application-owned model and framework objects."""

__all__ = ["LangChainStructuredLLM"]


def __getattr__(name: str):
    if name == "LangChainStructuredLLM":
        from semantic_context_engine.integrations.langchain import LangChainStructuredLLM

        return LangChainStructuredLLM
    raise AttributeError(name)
