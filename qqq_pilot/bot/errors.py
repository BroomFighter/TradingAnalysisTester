"""Error types shared by QQQ Pilot."""


class QQQPilotError(Exception):
    """Base error for QQQ Pilot."""


class ConfigError(QQQPilotError):
    """The configuration file is missing a value or contains a bad combination."""


class BrokerError(QQQPilotError):
    """The broker rejected a request or could not be reached."""


class JournalCompletenessError(QQQPilotError):
    """A closed trade is missing information required by the trade journal."""


class LockError(QQQPilotError):
    """Another bot instance already holds the lock file."""


class CheckError(QQQPilotError):
    """A startup check failed."""
