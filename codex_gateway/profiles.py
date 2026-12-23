from __future__ import annotations

import copy


def apply_standard_profile(template: dict) -> tuple[str, dict]:
    """Return a conservative Responses profile for an unbundled model.

    The installed Codex template is designed for its bundled models.  It can
    use the Responses Lite wire format, which puts tool declarations in
    ``input[].additional_tools`` instead of top-level ``tools``.  An arbitrary
    third-party upstream may accept the request but ignore those declarations,
    leaving tool calls as plain text in the model's answer.

    Unknown models therefore default to standard Responses with top-level
    tools and no bundled-provider streaming/feature extensions.  Known bundled
    models never go through this function; they keep the installed template.
    """

    entry = copy.deepcopy(template)
    entry.update(
        {
            "base_instructions": "",
            "shell_type": "shell_command",
            "use_responses_lite": False,
            "supports_reasoning_summaries": True,
            "supports_parallel_tool_calls": True,
            "support_verbosity": False,
            "truncation_policy": {"mode": "bytes", "limit": 10000},
            "experimental_supported_tools": [],
            "supports_image_detail_original": False,
            "default_reasoning_level": "medium",
            "supported_reasoning_levels": [
                {"effort": "low", "description": "Light reasoning"},
                {"effort": "medium", "description": "Balanced reasoning"},
                {"effort": "high", "description": "Deep reasoning"},
                {"effort": "xhigh", "description": "Extra high reasoning depth"},
                {"effort": "max", "description": "Maximum reasoning depth"},
            ],
        }
    )
    for key in (
        "prefer_websockets",
        "model_messages",
        "default_verbosity",
        "web_search_tool_type",
        "supports_search_tool",
        "service_tiers",
        "additional_speed_tiers",
        "default_service_tier",
        "comp_hash",
        "auto_compact_token_limit",
        "auto_review_model_override",
        "node_repl_disabled",
        "node_repl_auto_review_required",
        "include_skills_usage_instructions",
        "include_apps_usage_instructions",
        "include_plugin_usage_instructions",
        "multi_agent_version",
        "multi_agent_reasoning_effort",
        "tool_mode",
        "supports_experimental_context",
        "supports_reasoning_effort_updates",
        "supports_reasoning_summary_parameter",
        "reasoning_summary_format",
    ):
        entry.pop(key, None)
    return "标准 Responses", entry
