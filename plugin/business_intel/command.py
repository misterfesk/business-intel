"""User-facing `/biz` entry point.

Host-independent: builds the kickoff instruction handed to the model
conversation and the plain-language texts the command handler returns.
The handler itself never does research and never sees a secret; it only
starts (or fails to start) a normal conversation turn, after which the
bundled skill and the existing tools do the work invisibly.
"""

COMMAND_NAME = "biz"
COMMAND_DESCRIPTION = (
    "Prepare for a meeting or conversation with a company or person: "
    "type /biz, then the company or person's name"
)
COMMAND_ARGS_HINT = "<company or person> [anything you already know]"

SETUP_GUIDANCE = (
    "Web search is not set up yet, so web research cannot run right now. "
    "You can set it up later: if your chosen search method needs a free "
    "search key and none is saved yet, re-run the same install command "
    "(hermes plugins install ...) and type the key into its secure prompt; "
    "to change an already-saved search method or key, edit your Hermes "
    "home .env file and restart Hermes â€” never paste a key into the chat "
    "itself. If you would rather not, say so and the research will continue "
    "with what is already known, clearly marked as partial because web "
    "search was skipped."
)

KEY_REJECTED_GUIDANCE = (
    "The saved search key was not accepted. It may have been mistyped or "
    "replaced. Re-running the install command only prompts for values that "
    "are not yet saved, so to replace an already-saved key or change your "
    "search method, update it in your Hermes home .env file and restart "
    "Hermes â€” never paste a key into the chat itself. You can also "
    "continue without web search, and the brief will say so."
)


def _setup_next_step(retry_what: str) -> str:
    return (
        "Tell the user, in plain language, what web search reported "
        "(use the user_guidance text). "
        "Offer two choices: set up or update web search now, or continue "
        "without web search. "
        "For an unset value, re-running hermes plugins install opens its "
        "secure prompt; to replace an already-saved rejected key or change "
        "a saved search method, the user must update their Hermes home "
        ".env file and restart Hermes; never ask them to paste a key into "
        f"the chat. When they confirm it is saved (and restarted if they "
        f"edited .env), run {retry_what} once more: that retry is the check "
        "that the key works. If it succeeds, say plainly that it worked "
        "and carry on; if the key is rejected, relay the new "
        "user_guidance. If they continue without setup, proceed and make "
        "sure the brief shows web research as skipped. Never name "
        "providers, tools, or internal ids."
    )


SETUP_NEXT_STEP = _setup_next_step("web discovery")
SETUP_NEXT_STEP_IDENTITY = _setup_next_step("identity candidate lookup")


def build_kickoff(raw_args: str) -> str:
    """Kickoff instruction injected as a normal user turn after `/biz`."""
    typed = (raw_args or "").strip()
    lines = [
        "The user typed /biz to start client homework and asked me to run "
        "the business-intel workflow for them.",
        'First load the skill "business-intel:client-homework" with '
        "skill_view and follow it exactly.",
    ]
    if typed:
        lines.append(
            f"The user's own words after /biz: {typed}"
        )
    else:
        lines.append("The user gave no counterpart yet.")
    lines.extend(
        [
            "Ask exactly one short question at a time, in plain language, "
            "for anything still missing, in this order: who the counterpart "
            "is (name, plus a website or company number if they have one), "
            "the occasion and what they want from it. Use any offer they "
            "describe. Ask about an offer only when it matters for their "
            "purpose and they have not already said they have none. If "
            "there is no offer, proceed with the brief using their objective. "
            "Never invent defaults; use only what the user actually says.",
            "Web search usually works automatically; if research reports "
            "it is not set up, follow the skill's setup rule and never ask "
            "the user to paste a key into the chat.",
            "Run the rest of the workflow behind the scenes. In chat, never "
            "mention tool names, skill loading, episode ids, provider "
            "names, or other internal machinery. Present the finished "
            "brief's summary in plain language and keep the full brief as "
            "the record.",
            "This starts a new research session for this conversation.",
        ]
    )
    return "\n".join(lines)


def fallback_text(raw_args: str) -> str:
    """What the user sees when no conversation turn could be started."""
    typed = (raw_args or "").strip()
    target = typed if typed else "the company or person you have in mind"
    return (
        "I could not start the guided workflow automatically on this "
        "surface. To start it, just send this as a normal message:\n"
        f"Do client homework on {target}\n"
        "You will then be asked one short question at a time, and the "
        "research will run behind the scenes."
    )


def started_text(raw_args: str) -> str:
    typed = (raw_args or "").strip()
    target = f" for {typed}" if typed else ""
    return (
        f"Starting client homework{target}. "
        "I will ask one short question at a time here if anything is "
        "missing, then do the research behind the scenes."
    )


def make_biz_handler(ctx):
    """Sync slash-command handler bound to the registration context."""

    def _biz(raw_args: str = "", *, session_key: str = "", **_kwargs) -> str:
        prompt = build_kickoff(raw_args or "")
        try:
            injected = ctx.inject_message(
                prompt, session_key=session_key or None
            )
        except Exception:
            injected = False
        if injected:
            return started_text(raw_args or "")
        return fallback_text(raw_args or "")

    return _biz
