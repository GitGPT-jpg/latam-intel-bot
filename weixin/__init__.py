"""Private, text-only Weixin ClawBot channel for invited readers."""

from config import config


def live() -> bool:
    return config.WEIXIN_ENABLED and not config.DRY_RUN
