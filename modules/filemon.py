# File monitor module for the meshing-around bot
# 2024 Kelly Keeton K7MHI

from modules.log import logger
from modules.paths import path_in_repo
from modules.settings import (
    file_monitor_file_path,
    news_file_path,
    news_random_line_only,
    news_block_mode,
    allowXcmd,
    bbs_admin_list,
    xCmd2factorEnabled,
    xCmd2factor_timeout,
    enable_runShellCmd
    )
import asyncio
import random
import os
import re
import secrets
import subprocess
from datetime import datetime, timedelta

trap_list_filemon = ("readnews",)

NEWS_DATA_DIR = os.path.join(os.path.dirname(__file__), '..', 'data')
newsSourcesList = []

def read_file(file_monitor_file_path, random_line_only=False, news_block_mode=False):
    try:
        if not os.path.exists(file_monitor_file_path):
            if file_monitor_file_path == "bee.txt":
                return "🐝buzz 💐buzz buzz🍯"
            return None
        if news_block_mode:
            with open(file_monitor_file_path, 'r', encoding='utf-8') as f:
                content = f.read().replace('\r\n', '\n').replace('\r', '\n')
                blocks = []
                block = []
                for line in content.split('\n'):
                    if line.strip() == '':
                        if block:
                            blocks.append('\n'.join(block).strip())
                            block = []
                    else:
                        block.append(line)
                if block:
                    blocks.append('\n'.join(block).strip())
                blocks = [b for b in blocks if b]
                return random.choice(blocks) if blocks else None
        elif random_line_only:
            # read a random line from the file
            with open(file_monitor_file_path, 'r', encoding='utf-8') as f:
                lines = [line.strip() for line in f if line.strip()]
                return random.choice(lines) if lines else None
        else:
            # read the whole file
            with open(file_monitor_file_path, 'r', encoding='utf-8') as f:
                content = f.read()
            return content
    except Exception as e:
        logger.warning(f"FileMon: Error reading file: {file_monitor_file_path}")
        return None

def parse_readnews_source(message: str):
    """Parse optional news source from a readnews command message.

    Strips a leading ``!`` so ``!readnews`` / ``!readnews mesh`` match the bare
    forms. Returns ``None`` for the default news file, or a source name for
    ``{source}_news.txt``. Returns ``"?"`` when the message asks for help.
    """
    msg = (message or "").strip()
    if msg.startswith("!"):
        msg = msg[1:].lstrip()
    msg_lower = msg.lower()
    if "?" in msg_lower:
        return "?"
    if "readnews" not in msg_lower:
        return None
    source = msg_lower.replace("readnews", "", 1).strip()
    return source or None


_NEWS_SOURCE_RE = re.compile(r'^[a-z0-9_-]+$')


def is_valid_news_source(source) -> bool:
    """Quelle für ``readnews <Quelle>``: bekannter Name oder nur a-z, 0-9, _ und - (kein Pfad)."""
    name = str(source or "")
    if _NEWS_SOURCE_RE.match(name):
        return True
    return name in [str(s).lower() for s in newsSourcesList]


def read_news(source=None, random_line_only=False, news_block_mode=False):
    # Reads the news file. If a source is provided, reads {source}_news.txt.
    if source:
        if not is_valid_news_source(source):
            # der Name kommt aus dem Nachrichtentext: nichts außerhalb von data/ lesen
            logger.warning("FileMon: readnews source rejected")
            return None
        file_path = os.path.join(NEWS_DATA_DIR, f"{source}_news.txt")
    else:
        # Resolve the main news file relative to the repo root (same as the web
        # admin's path_in_repo), so !readnews reads exactly the file the Web UI
        # writes — regardless of process cwd or the configured news_file_path form.
        file_path = path_in_repo(news_file_path)
    # Block mode takes precedence over line mode
    if news_block_mode:
        return read_file(file_path, random_line_only=False, news_block_mode=True)
    elif random_line_only:
        return read_file(file_path, random_line_only=True, news_block_mode=False)
    else:
        return read_file(file_path)
    
def write_news(content, append=False):
    # write the news file on demand
    try:
        file_path = path_in_repo(news_file_path)
        with open(file_path, 'a' if append else 'w', encoding='utf-8') as f:
            #f.write(content)
            logger.info(f"FileMon: Updated {file_path}")
        return True
    except Exception as e:
        logger.warning(f"FileMon: Error writing file: {file_path}")
        return False

async def watch_file():
    # Watch the file for changes and return the new content when it changes
    if not os.path.exists(file_monitor_file_path):
        return None
    else:
        last_modified_time = os.path.getmtime(file_monitor_file_path)
        while True:
            current_modified_time = os.path.getmtime(file_monitor_file_path)
            if current_modified_time != last_modified_time:
                # File has been modified
                content = read_file(file_monitor_file_path)
                last_modified_time = current_modified_time
                # Cleanup the content
                content = content.replace('\n', ' ').replace('\r', '').strip()
                if content:
                    return content
            await asyncio.sleep(1)  # Check every

def call_external_script(message, script="runShell.sh"):
    # If no path is given, assume script/ directory
    if "/" not in script and "\\" not in script:
        script = os.path.join("script", script)
    try:
        current_working_directory = os.getcwd()
        script_path = os.path.join(current_working_directory, script)

        if not os.path.exists(script_path):
            # Try the raw script name
            script_path = script
            if not os.path.exists(script_path):
                logger.warning(f"FileMon: Script not found: {script_path}")
                return "sorry I can't do that"

        result = subprocess.run(
            ["bash", script_path, message],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode != 0:
            logger.error(f"FileMon: Script error: {result.stderr.strip()}")
            return None

        output = result.stdout.strip()
        return output if output else None
    except Exception as e:
        logger.warning(f"FileMon: Error calling external script: {e}")
        return None


waitingXroom = {}   # {message_from_id: (expected_answer, original_command, timestamp)}
X2FA_MAX_AGE_SECONDS = 60  # die Rückfrage verfällt spätestens nach 60 s


def handleShellCmd(message, message_from_id, channel_number, isDM, deviceID):
    if not allowXcmd:
        return "x: command is disabled"
    if not enable_runShellCmd:
        # gilt auch für den 2FA-Zweig: ohne enable_runShellCmd wird nichts ausgeführt
        logger.debug("FileMon: x: command is disabled by no enable_runShellCmd")
        return "command is disabled"
    if str(message_from_id) not in bbs_admin_list:
        logger.warning(f"FileMon: Unauthorized x: command attempt from {message_from_id}")
        return "x: command not authorized"
    if not isDM:
        return "x: command not authorized in group chat"
    # Admin-Nummer allein reicht nicht (fälschbar): DM an den Bot + PKI
    from modules.system import ADMIN_AUTH_REFUSED, is_authenticated_admin

    if not is_authenticated_admin(message_from_id):
        logger.warning(f"FileMon: x: command from {message_from_id} without authenticated admin DM refused")
        return ADMIN_AUTH_REFUSED

    # 2FA logic
    if xCmd2factorEnabled:
        timeNOW = datetime.utcnow()
        # If user is waiting for 2FA, treat message as answer
        if message_from_id in waitingXroom:
            answer = message[2:].strip() if message.lower().startswith("x:") else message.strip()
            # ein Versuch: die wartende Rückfrage wird in jedem Fall verbraucht
            expected, orig_command, ts = waitingXroom.pop(message_from_id)
            if timeNOW - ts > timedelta(seconds=min(int(xCmd2factor_timeout), X2FA_MAX_AGE_SECONDS)):
                return "x2FA timed out, please try again"
            if secrets.compare_digest(answer.encode("utf-8"), str(expected).encode("utf-8")):
                # Run the original command
                try:
                    logger.info(f"FileMon: Running shell command from {message_from_id}: {orig_command}")
                    result = subprocess.run(orig_command, shell=True, capture_output=True, text=True, timeout=10, start_new_session=True)
                    output = result.stdout.strip()
                    return output if output else "✅ x: processed finished, no output"
                except Exception as e:
                    logger.warning(f"FileMon: Error running shell command: {e}")
                    logger.debug(f"FileMon: This command is not good for use over the mesh network")
                    return "x: error running command"
            else:
                logger.warning(f"FileMon: 🚨Incorrect 2FA answer from {message_from_id}, pending command cancelled")
                return "x2FA incorrect, command cancelled"
        # If not waiting, treat as new command and issue challenge
        if message.lower().startswith("x:"):
            command = message[2:].strip()
            # Zwei nicht vorhersagbare Zahlen (secrets statt Uhrzeit + Node-Nummer)
            a = 10 + secrets.randbelow(90)
            b = 10 + secrets.randbelow(90)
            expected = a + b
            waitingXroom[message_from_id] = (expected, command, timeNOW)
            return f"x2FA required.\nReply `x: answer`\nWhat is {a} + {b}? "
        else:
            return "invalid command format"

    # If we reach here, 2FA is disabled or passed
    if enable_runShellCmd:
        if message.lower().startswith("x:"):
            command = message[2:].strip()
        else:
            return "invalid command format"
        try:
            logger.info(f"FileMon: Running shell command from {message_from_id}: {command}")
            result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=10, start_new_session=True)
            output = result.stdout.strip()
            return output if output else "x: command executed with no output"
        except Exception as e:
            logger.warning(f"FileMon: Error running shell command: {e}")
            logger.debug(f"FileMon: This command is not good for use over the mesh network")
            return "error running command"
    else:
        logger.debug("FileMon: x: command is disabled by no enable_runShellCmd")
        return "command is disabled"

def initNewsSources():
    #check for the files _news.txt and add to the newsHeadlines list
    global newsSourcesList
    newsSourcesList = []
    for file in os.listdir(NEWS_DATA_DIR):
        if file.endswith('_news.txt'):
            source = file[:-9]  # remove _news.txt
            newsSourcesList.append(source)
    if newsSourcesList:
        return True
    logger.info("FileMon: No news sources found")
    return False

#initialize the headlines on startup
initNewsSources()
