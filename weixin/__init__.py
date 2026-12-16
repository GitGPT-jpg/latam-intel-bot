"""Private text and image briefings for invited Weixin ClawBot readers."""

from config import config


def live() -> bool:
    return config.WEIXIN_ENABLED and not config.DRY_RUN
