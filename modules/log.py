import logging
import os
from logging.handlers import TimedRotatingFileHandler

import modules.settings as my_settings
from modules.paths import path_in_repo

_logs_dir = path_in_repo("logs")
os.makedirs(_logs_dir, exist_ok=True)
# if LOGGING_LEVEL is not set in settings.py, default to DEBUG
if not my_settings.LOGGING_LEVEL:
    my_settings.LOGGING_LEVEL = "DEBUG"

LOGGING_LEVEL = getattr(logging, my_settings.LOGGING_LEVEL)

class CustomFormatter(logging.Formatter):
    grey = '\x1b[38;21m'
    white = '\x1b[38;5;231m'
    blue = '\x1b[38;5;39m'
    yellow = '\x1b[38;5;226m'
    red = '\x1b[38;5;196m'
    green = '\x1b[38;5;46m'
    purple = '\x1b[38;5;129m'
    bold_red = '\x1b[31;1m'
    bold_white = '\x1b[37;1m'
    reset = '\x1b[0m'

    def __init__(self, fmt):
        super().__init__()
        self.fmt = fmt
        self.FORMATS = {
            logging.DEBUG: self.blue + self.fmt + self.reset,
            logging.INFO: self.white + self.fmt + self.reset,
            logging.WARNING: self.yellow + self.fmt + self.reset,
            logging.ERROR: self.red + self.fmt + self.reset,
            logging.CRITICAL: self.bold_red + self.fmt + self.reset
        }

    def format(self, record):
        log_fmt = self.FORMATS.get(record.levelno)
        formatter = logging.Formatter(log_fmt)
        return formatter.format(record)
    
class plainFormatter(logging.Formatter):
    ansi_codes = [
        '\x1b[38;21m', '\x1b[38;5;231m', '\x1b[38;5;39m', '\x1b[38;5;226m',
        '\x1b[38;5;196m', '\x1b[38;5;46m', '\x1b[38;5;129m', '\x1b[31;1m',
        '\x1b[37;1m', '\x1b[0m'
    ]

    def format(self, record):
        message = super().format(record)
        for code in self.ansi_codes:
            message = message.replace(code, '')
        return message

# Create logger
logger = logging.getLogger("MeshBot System Logger")
logger.setLevel(LOGGING_LEVEL)
logger.propagate = False

msgLogger = logging.getLogger("MeshBot Messages Logger")
msgLogger.setLevel(logging.INFO)
msgLogger.propagate = False

# Define format for logs
logFormat = '%(asctime)s | %(levelname)8s | %(message)s'
msgLogFormat = '%(asctime)s | %(message)s'

# Create stdout handler for logging to the console
stdout_handler = logging.StreamHandler()
# Set level for stdout handler (logs DEBUG level and above)
stdout_handler.setLevel(LOGGING_LEVEL)
# Set format for stdout handler
stdout_handler.setFormatter(CustomFormatter(logFormat))
# Add handlers to the logger
logger.addHandler(stdout_handler)

def _attach_rotating_file(
    target_logger: logging.Logger,
    rel_path: str,
    *,
    level: int,
    formatter: logging.Formatter,
    label: str,
) -> None:
    """Attach TimedRotatingFileHandler; keep bot alive if logs/ is not writable."""
    path = path_in_repo(rel_path)
    try:
        handler = TimedRotatingFileHandler(
            path,
            when="midnight",
            backupCount=my_settings.log_backup_count,
            encoding="utf-8",
        )
    except OSError as exc:
        # Common after sudo update.sh left meshbot.log root-owned — bot still runs
        # on stdout, but Statistik/Admin see a frozen log until permissions are fixed.
        print(
            f"WARNING: cannot write {label} at {path} ({exc}). "
            f"Check ownership (service user) and SyslogToFile/LogMessagesToFile; "
            f"e.g. sudo bash etc/set-permissions.sh <bot-user> .",
            flush=True,
        )
        return
    handler.setLevel(level)
    handler.setFormatter(formatter)
    target_logger.addHandler(handler)


if my_settings.syslog_to_file:
    _attach_rotating_file(
        logger,
        "logs/meshbot.log",
        level=LOGGING_LEVEL,
        formatter=plainFormatter(logFormat),
        label="meshbot.log",
    )

if my_settings.log_messages_to_file:
    _attach_rotating_file(
        msgLogger,
        "logs/messages.log",
        level=logging.INFO,
        formatter=logging.Formatter(msgLogFormat),
        label="messages.log",
    )

# Pretty Timestamp
def getPrettyTime(seconds):
    # convert unix time to minutes, hours, days, or years for simple display
    if seconds < 60:
        return f"{int(seconds)}s"
    elif seconds < 3600:
        return f"{int(round(seconds / 60))}m"
    elif seconds < 86400:
        return f"{int(round(seconds / 3600))}h"
    elif seconds < 31536000:
        return f"{int(round(seconds / 86400))}d"
    else:
        return f"{int(round(seconds / 31536000))}y"