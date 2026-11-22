"""Provider-aware output limits; reviewer and generator retain the same model ID."""

from urllib.parse import urlparse


def is_deepseek(settings):
    return urlparse(settings.llm_base_url).hostname == "api.deepseek.com"


def output_options(settings, *, reviewer=False):
    limit = settings.reviewer_max_output_tokens if reviewer else settings.llm_max_output_tokens
    if not is_deepseek(settings):
        return {"max_completion_tokens": limit}
    extra = {"max_tokens": limit}
    if reviewer:
        effort = settings.reviewer_reasoning_effort
        extra["thinking"] = {"type": "disabled" if effort == "none" else "enabled"}
        if effort != "none":
            extra["reasoning_effort"] = effort
    return {"extra_body": extra}
