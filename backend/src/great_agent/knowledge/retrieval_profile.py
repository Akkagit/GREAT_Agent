"""Process-wide release choice, inherited by the isolated parser worker."""
import os


def use_v3() -> bool:
    """Only a deliberate operator opt-in changes parsing and chat selection."""
    return os.environ.get("GREAT_AGENT_RETRIEVAL_PROFILE", "").strip().casefold() == "v3"
