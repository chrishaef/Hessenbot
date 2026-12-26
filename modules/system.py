# helper functions and init for system related tasks
# K7MHI Kelly Keeton 2024

import meshtastic.serial_interface #pip install meshtastic or use launch.sh for venv
import meshtastic.tcp_interface
import meshtastic.ble_interface
import os
import pickle
import time
import json
import asyncio
import threading
import urllib.request
import random
import re
import base64
# not ideal but needed?
import contextlib # for suppressing output on watchdog
import io # for suppressing output on watchdog
# homebrew 'modules'
from modules.settings import *
from modules.log import logger, getPrettyTime, CustomFormatter
from modules.channel_test_reply import build_test_reply, hop_count_label as _hop_count_label, parse_hop_info as _parse_hop_info
from modules.paths import ensure_parent_dir, path_in_repo
import modules.nodedb as _ndb


def _mesh_leaderboard_pkl_path() -> str:
    return path_in_repo("data/leaderboard.pkl")


# Global Variables
trap_list = ("cmd","cmd?","bannode",) # base commands
from modules.locale_de import HELP_PREFIX

help_message = HELP_PREFIX
asyncLoop = asyncio.new_event_loop()
multiPingList = [{'message_from_id': 0, 'count': 0, 'type': '', 'deviceID': 0, 'channel_number': 0, 'startCount': 0}]
interface_retry_count = 3
_interface_reconnecting: set[int] = set()
# Set True in exit_handler before closing interfaces so connection.lost
# from an orderly SIGINT/shutdown does not schedule reconnect or log WARNING.
bot_shutting_down: bool = False

# Ping Configuration
if ping_enabled:
    # ping, ack, test, cq, trace
    trap_list_ping = ("ping", "ack", "test", "trace", "🔔", "cq", "cqcq", "cqcqcq")
    trap_list = trap_list + trap_list_ping
    help_message = help_message + "ping, trace"

# Echo Configuration
if enableEcho:
    trap_list_echo = ("echo",)
    trap_list = trap_list + trap_list_echo
    help_message = help_message + ", echo"

# Sitrep Configuration
if sitrep_enabled:
    trap_list_sitrep = ("sitrep", "lheard", "sysinfo", "leaderboard")
    trap_list = trap_list + trap_list_sitrep
    help_message = help_message + ", sitrep, sysinfo, leaderboard"

# MOTD Configuration
if motd_enabled:
    trap_list_motd = ("motd",)
    trap_list = trap_list + trap_list_motd
    help_message = help_message + ", motd"

# SMTP Configuration
if enableSMTP:
    from modules.smtp import * # from the spudgunman/meshing-around repo
    trap_list = trap_list + trap_list_smtp
    help_message = help_message + ", email:, sms:"

# Emergency Responder Configuration
if emergency_responder_enabled:
    trap_list_emergency = ("emergency", "911", "112", "999", "police", "fire", "ambulance", "rescue")
    trap_list = trap_list + trap_list_emergency
    
# whoami Configuration
if whoami_enabled:
    trap_list_whoami = ("whoami", "📍", "whois")
    trap_list = trap_list + trap_list_whoami
    help_message = help_message + ", whoami"

# Antennenpflege (ant): Node-Besitzer pflegen Antennendaten; Übertragung an den MQTT-Webadmin
if antenna_enabled:
    from modules.antenna import initialize_antenna_database, trap_list_antenna

    trap_list = trap_list + trap_list_antenna
    help_message = help_message + ", ant"
    initialize_antenna_database()

# Solar Conditions Configuration
if solar_conditions_enabled:
    from modules.space import * # from the spudgunman/meshing-around repo
    trap_list = trap_list + trap_list_solarconditions # items hfcond, solar, sun, moon
    help_message = help_message + ", sun, hfcond, solar, moon"
    if n2yoAPIKey != "":
        help_message = help_message + ", satpass"
else:
    hf_band_conditions = False

# Command History Configuration
if enableCmdHistory:
    trap_list = trap_list + ("history",)
    #help_message = help_message + ", history"
    
# Location Configuration
if location_enabled:
    from modules.locationdata import * # from the spudgunman/meshing-around repo
    trap_list = trap_list + trap_list_location
    help_message = help_message + ", whereami, wx, howfar, loc"
    if metar_enabled:
        from modules.metar import trap_list_metar

        trap_list = trap_list + trap_list_metar
        help_message = help_message + ", metar"
    if enableDEalerts:
        from modules.globalalert import * # from the spudgunman/meshing-around repo
        trap_list = trap_list + trap_list_location_de
        help_message = help_message + ", dealert, warning"
    elif warn_enabled:
        # Warnspeicher (DAB+) ohne Onlinequellen: !warning aus dem lokalen Bestand
        trap_list = trap_list + ("warning",)
        help_message = help_message + ", warning"
    
    # Open-Meteo Configuration for worldwide weather
    if use_meteo_wxApi:
        from modules.wx_meteo import * # from the spudgunman/meshing-around repo
    if wx_extra_commands and use_meteo_wxApi:
        from modules.wx_extra import trap_list_wx_extra

        trap_list = trap_list + trap_list_wx_extra
        help_message = help_message + ", uv, regen, blitz"
    if blitz_watch_enabled and location_enabled:
        from modules.blitzwatch import initialize_blitzwatch_database, trap_list_blitzwatch

        trap_list = trap_list + trap_list_blitzwatch
        help_message = help_message + ", blitzwatch"
        initialize_blitzwatch_database()
    if repeater_lookup != False:
        help_message = help_message + ", rlist"

    if solar_conditions_enabled:
        help_message = help_message + ", howtall"

# BBS Configuration
if bbs_enabled:
    from modules.bbstools import * # from the spudgunman/meshing-around repo
    trap_list = trap_list + trap_list_bbs # items bbslist, bbspost, bbsread, bbsdelete, bbshelp
    help_message = help_message + ", bbslist, bbshelp"
else:
    bbs_help = False
    bbs_list_messages = False

if polls_enabled:
    from modules.polls import *  # poll
    trap_list = trap_list + trap_list_polls
    help_message = help_message + ", poll"

if dxspotter_enabled:
    from modules.dxspot import handledxcluster
    trap_list = trap_list + ("dx",)
    help_message = help_message + ", dx"

# Wikipedia Search Configuration
if wikipedia_enabled or use_kiwix_server:
    from modules.wiki import get_wikipedia_summary, get_kiwix_summary, get_wikipedia_summary
    trap_list = trap_list + ("wiki",)
    help_message = help_message + ", wiki"

# RSS Feed Configuration
if rssEnable or enable_headlines:
    if rssEnable:
        from modules.rss import get_rss_feed
        trap_list = trap_list + ("readrss",)
        help_message = help_message + ", readrss"
    if enable_headlines:
        from modules.rss import get_newsAPI
        trap_list = trap_list + ("latest",)
        help_message = help_message + ", latest"

# LLM Configuration
if llm_enabled:
    from modules.llm import * # from the spudgunman/meshing-around repo
    trap_list = trap_list + trap_list_llm # items ask:
    help_message = help_message + ", askai"

# Sentry Configuration
if sentry_enabled:
    from math import sqrt
    import geopy.distance # pip install geopy

# Store and Forward Configuration
if store_forward_enabled:
    trap_list = trap_list + ("messages",)
    help_message = help_message + ", messages"

# QRZ Configuration
if qrz_hello_enabled:
    from modules.qrz import * # from the spudgunman/meshing-around repo
    #trap_list = trap_list + trap_list_qrz # items qrz, qrz?, qrzcall
    #help_message = help_message + ", qrz"

# CheckList Configuration
if checklist_enabled:
    from modules.checklist import * # from the spudgunman/meshing-around repo
    trap_list = trap_list + trap_list_checklist # items checkin, checkout, checklist, purgein, purgeout
    help_message = help_message + ", checkin, checkout"

# Inventory and POS Configuration
if inventory_enabled:
    from modules.inventory import * # from the spudgunman/meshing-around repo
    trap_list = trap_list + trap_list_inventory # items item, itemlist, itemsell, etc.
    help_message = help_message + ", item, cart"

# File Monitor Configuration
if file_monitor_enabled or read_news_enabled or bee_enabled or enable_runShellCmd or cmdShellSentryAlerts:
    from modules.filemon import * # from the spudgunman/meshing-around repo
    if read_news_enabled:
        trap_list = trap_list + trap_list_filemon # items readnews
        help_message = help_message + ", readnews"
    # Bee Configuration uses file monitor module
    if bee_enabled:
        trap_list = trap_list + ("🐝",)
    # x: command for shell access
    if enable_runShellCmd and allowXcmd:
        trap_list = trap_list + ("x:",)

# clean up the help message
help_message = help_message.split(", ")
help_message.sort()
if len(help_message) > 20:
    # split in half for formatting
    help_message = help_message[:len(help_message)//2] + ["\nCMD?"] + help_message[len(help_message)//2:]
help_message = ", ".join(help_message)

# BLE dual interface prevention
ble_count = sum(1 for i in range(1, 10) if globals().get(f'interface{i}_type') == 'ble')
if ble_count > 1:
    logger.critical(f"System: Multiple BLE interfaces detected. Only one BLE interface is allowed. Exiting")
    exit()

def _tcp_host_port_for_interface(iface_num: int) -> tuple[str, int]:
    """Parse [interfaceN] hostname (optional host:port) for meshtasticd TCP."""
    host = globals().get(f"hostname{iface_num}", "127.0.0.1")
    port = 4403
    if isinstance(host, str) and ":" in host:
        maybe_host, maybe_port = host.rsplit(":", 1)
        if maybe_port.isdigit():
            host = maybe_host
            try:
                port = int(maybe_port)
            except ValueError:
                port = 4403
    return str(host), port


def open_mesh_interface(iface_num: int):
    """Open serial/tcp/ble interface (same options as startup and reconnect)."""
    interface_type = globals().get(f"interface{iface_num}_type")
    if interface_type == "serial":
        return meshtastic.serial_interface.SerialInterface(globals().get(f"port{iface_num}"))
    if interface_type == "tcp":
        host, port = _tcp_host_port_for_interface(iface_num)
        logger.debug(f"System: TCP interface{iface_num} -> {host}:{port}")
        return meshtastic.tcp_interface.TCPInterface(hostname=host, portNumber=port)
    if interface_type == "ble":
        return meshtastic.ble_interface.BLEInterface(globals().get(f"mac{iface_num}"))
    raise ValueError(f"Unsupported interface type: {interface_type!r}")


def mesh_interface_index(iface) -> int | None:
    for i in range(1, 10):
        if globals().get(f"interface{i}") is iface:
            return i
    return None


def mark_interface_for_retry(iface_num: int, reason: str = "") -> None:
    """Queue interface for watchdog reconnect. No-op during orderly shutdown."""
    if bot_shutting_down:
        return
    if 1 <= iface_num <= 9 and globals().get(f"interface{iface_num}_enabled"):
        globals()[f"retry_int{iface_num}"] = True
        if reason:
            logger.warning(f"System: interface{iface_num} queued for reconnect ({reason})")


# Initialize interfaces
logger.debug(f"System: Initializing Interfaces")
interface1 = interface2 = interface3 = interface4 = interface5 = interface6 = interface7 = interface8 = interface9 = None
retry_int1 = retry_int2 = retry_int3 = retry_int4 = retry_int5 = retry_int6 = retry_int7 = retry_int8 = retry_int9 = False
myNodeNum1 = myNodeNum2 = myNodeNum3 = myNodeNum4 = myNodeNum5 = myNodeNum6 = myNodeNum7 = myNodeNum8 = myNodeNum9 = 777
max_retry_count1 = max_retry_count2 = max_retry_count3 = max_retry_count4 = max_retry_count5 = max_retry_count6 = max_retry_count7 = max_retry_count8 = max_retry_count9 = interface_retry_count
for i in range(1, 10):
    interface_type = globals().get(f'interface{i}_type')
    if not interface_type or interface_type == 'none' or globals().get(f'interface{i}_enabled') == False:
        # no valid interface found
        continue
    try:
        if globals().get(f'interface{i}_enabled'):
            globals()[f'interface{i}'] = open_mesh_interface(i)
    except Exception as e:
        globals()[f'interface{i}'] = None
        mark_interface_for_retry(i, f"startup failed: {e}")
        logger.critical(
            f"System: Interface{i} not available at startup ({e}). "
            "Bot continues (web UI, watchdog); start meshtasticd or fix hostname/port."
        )

# Populate persistent nodeDB from all interfaces that came up
for _i in range(1, 10):
    _iface = globals().get(f'interface{_i}')
    if _iface is not None:
        _ndb.populate_from_interface(_iface)

# Get my node numbers for global use
my_node_ids = [globals().get(f'myNodeNum{i}') for i in range(1, 10)]

# Get the node number of the devices, check if the devices are connected meshtastic devices
for i in range(1, 10):
    if globals().get(f'interface{i}') and globals().get(f'interface{i}_enabled'):
        try:
            globals()[f'myNodeNum{i}'] = globals()[f'interface{i}'].getMyNodeInfo()['num']
            logger.debug(f"System: Initalized Radio Device{i} Node Number: {globals()[f'myNodeNum{i}']}")
        except Exception as e:
            logger.critical(f"System: critical error initializing interface{i} {e}")
    else:
        globals()[f'myNodeNum{i}'] = 777

# Fetch channel list from each device
_channel_cache = None


def _modem_preset_label(node) -> str:
    """Human LoRa preset name (ShortSlow, LongFast, …) for unnamed PRIMARY channels."""
    try:
        from meshtastic.protobuf import config_pb2

        preset = int(node.localConfig.lora.modem_preset)
        raw = config_pb2.Config.LoRaConfig.ModemPreset.Name(preset)
        return raw.replace("_", " ").title().replace(" ", "")
    except Exception:
        return ""


def _psk_admin_string(psk) -> str:
    """PSK as used by the Meshtastic CLI: none / default / simpleN / base64:…"""
    try:
        raw = bytes(psk) if psk else b""
    except Exception:
        return ""
    if not raw or raw == b"\x00":
        return "none"
    if len(raw) == 1:
        if raw[0] == 1:
            return "default"
        if raw[0] > 1:
            return f"simple{raw[0] - 1}"
    try:
        from meshtastic import util as mesh_util

        return mesh_util.toStr(raw)
    except Exception:
        import base64

        return "base64:" + base64.b64encode(raw).decode("ascii")


def _channel_display_name(name: str, index: int, role: int | str, preset_label: str) -> str:
    n = (name or "").strip()
    if n and not n.lower().startswith("channel"):
        return n
    role_s = str(role).upper() if not isinstance(role, int) else (
        {0: "DISABLED", 1: "PRIMARY", 2: "SECONDARY"}.get(role, "")
    )
    if role_s == "PRIMARY" and preset_label:
        return preset_label
    return f"Kanal {index}"


def read_interface_channel_slots(iface_id: int) -> list:
    """Live channel slots 0–7 from the connected node's protobuf (not the hash cache).

    Each item: index, name, label, role, role_name, psk, psk_kind, uplink, downlink.
    """
    iface = globals().get(f"interface{iface_id}")
    if not iface or not globals().get(f"interface{iface_id}_enabled"):
        return []
    node = getattr(iface, "localNode", None)
    if node is None:
        try:
            node = iface.getNode("^local")
        except Exception:
            return []
    raw = getattr(node, "channels", None)
    if not raw:
        return []
    preset = _modem_preset_label(node)
    role_names = {0: "DISABLED", 1: "PRIMARY", 2: "SECONDARY"}
    out = []
    for i, ch in enumerate(list(raw)[:8]):
        if ch is None:
            continue
        try:
            settings = ch.settings
            role_i = int(ch.role)
            try:
                idx = int(ch.index)
            except Exception:
                idx = i
            if idx < 0:
                idx = i
            name = str(getattr(settings, "name", "") or "").strip()
            psk_bytes = bytes(settings.psk) if getattr(settings, "psk", None) else b""
            try:
                from meshtastic import util as mesh_util

                psk_kind = mesh_util.pskToString(psk_bytes)
            except Exception:
                psk_kind = ""
            try:
                from meshtastic.util import generate_channel_hash

                ch_hash = int(generate_channel_hash(name, psk_bytes))
            except Exception:
                ch_hash = None
            out.append(
                {
                    "index": idx if 0 <= idx <= 7 else i,
                    "name": name,
                    "label": _channel_display_name(name, idx if idx >= 0 else i, role_i, preset),
                    "role": role_i,
                    "role_name": role_names.get(role_i, str(role_i)),
                    "psk": _psk_admin_string(psk_bytes),
                    "psk_kind": psk_kind,
                    "hash": ch_hash,
                    "uplink": bool(getattr(settings, "uplink_enabled", False)),
                    "downlink": bool(getattr(settings, "downlink_enabled", False)),
                }
            )
        except Exception as e:
            logger.debug(f"System: channel slot {i} parse failed: {e}")
    return out


def build_channel_cache(force_refresh: bool = False):
    """
    Build and cache channel_list from interfaces once (or when forced).
    """
    global _channel_cache
    if _channel_cache is not None and not force_refresh:
        return _channel_cache

    cache = []
    for i in range(1, 10):
        if not globals().get(f'interface{i}') or not globals().get(f'interface{i}_enabled'):
            continue
        try:
            channel_dict = {}
            slots = read_interface_channel_slots(i)
            if slots:
                for slot in slots:
                    if slot["role_name"] not in ("PRIMARY", "SECONDARY"):
                        continue
                    label = slot["label"] or slot["name"] or f"Channel{slot['index']}"
                    # Unique dict key: prefer real name, else label+index
                    key = slot["name"] or f"{label}#{slot['index']}"
                    channel_dict[key] = {
                        "number": slot["index"],
                        "hash": slot.get("hash"),
                        "label": label,
                        "role": slot["role_name"],
                    }
            else:
                # Fallback: hash table (older API / channels not yet loaded)
                node = globals()[f'interface{i}'].getNode('^local')
                try:
                    ch_hash_table_raw = node.get_channels_with_hash()
                except Exception:
                    logger.warning(f"System: API version error update API `pip3 install --upgrade meshtastic[cli]`")
                    ch_hash_table_raw = []
                preset = _modem_preset_label(node)
                if isinstance(ch_hash_table_raw, list):
                    for entry in ch_hash_table_raw:
                        channel_name = (entry.get("name") or "").strip()
                        channel_number = entry.get("index")
                        ch_hash = entry.get("hash")
                        role = entry.get("role", "")
                        if role in ("PRIMARY", "SECONDARY"):
                            label = _channel_display_name(
                                channel_name, channel_number, role, preset
                            )
                            key = channel_name or f"{label}#{channel_number}"
                            channel_dict[key] = {
                                "number": channel_number,
                                "hash": ch_hash,
                                "label": label,
                                "role": role,
                            }
                elif isinstance(ch_hash_table_raw, dict):
                    for channel_name, ch_hash in ch_hash_table_raw.items():
                        channel_dict[channel_name] = {"number": None, "hash": ch_hash}
            cache.append({"interface_id": i, "channels": channel_dict})
            logger.debug(f"System: Fetched Channel List from Device{i} (cached)")
        except Exception as e:
            logger.debug(f"System: Error fetching channel list from Device{i}: {e}")

    _channel_cache = cache
    return _channel_cache


def normalize_mesh_channel_index(raw, iface_id: int = 1) -> int:
    """Map MeshPacket.channel (local slot 0–7 or XOR-hash) to the local slot index."""
    if raw is None or raw is False:
        return 0
    try:
        raw_i = int(raw)
    except (TypeError, ValueError):
        return 0

    hash_to_idx: dict[int, int] = {}
    known_idx = set()
    try:
        for slot in read_interface_channel_slots(int(iface_id or 1)) or []:
            if slot.get("role_name") not in ("PRIMARY", "SECONDARY"):
                continue
            idx = int(slot["index"])
            known_idx.add(idx)
            h = slot.get("hash")
            if h is not None:
                hash_to_idx[int(h)] = idx
    except Exception:
        pass

    if not hash_to_idx:
        try:
            for device in build_channel_cache() or []:
                if iface_id and device.get("interface_id") != iface_id:
                    continue
                for info in (device.get("channels") or {}).values():
                    if not isinstance(info, dict):
                        continue
                    num = info.get("number")
                    h = info.get("hash")
                    if num is not None:
                        known_idx.add(int(num))
                    if h is not None and num is not None:
                        hash_to_idx[int(h)] = int(num)
        except Exception:
            pass

    if raw_i > 7:
        return int(hash_to_idx.get(raw_i, raw_i))
    if raw_i in hash_to_idx and raw_i not in known_idx:
        return int(hash_to_idx[raw_i])
    if 0 <= raw_i <= 7:
        return raw_i
    return int(hash_to_idx.get(raw_i, raw_i))


def refresh_channel_cache():
    """Force rebuild of channel cache (call only when channel config changes)."""
    return build_channel_cache(force_refresh=True)

channel_list = build_channel_cache()
#print(f"System: Channel Cache Built: {channel_list}")

#### FUN-ctions ####
def resolve_channel_name(channel_number, rxNode=1, interface_obj=None):
    """
    Resolve a channel number/hash to its name using cached channel list.
    """
    try:
        # ensure cache exists (cheap)
        cached = build_channel_cache()
        # quick search in cache first (no node calls)
        for device in cached:
            if rxNode and device.get("interface_id") != rxNode:
                continue
            device_channels = device.get("channels", {}) or {}
            # info is dict: {name: {'number': X, 'hash': Y}}
            for chan_name, info in device_channels.items():
                try:
                    if isinstance(info, dict):
                        if str(info.get('number')) == str(channel_number) or str(info.get('hash')) == str(channel_number):
                            display = (info.get("label") or chan_name or "").strip()
                            return (display, info.get('number') or info.get('hash'))
                    else:
                        if str(info) == str(channel_number):
                            return (chan_name, info)
                except Exception:
                    continue
            if rxNode:
                break
        # fallback: any interface (e.g. dashboard without rxNode)
        if rxNode:
            for device in cached:
                device_channels = device.get("channels", {}) or {}
                for chan_name, info in device_channels.items():
                    try:
                        if isinstance(info, dict):
                            if str(info.get('number')) == str(channel_number) or str(info.get('hash')) == str(channel_number):
                                display = (info.get("label") or chan_name or "").strip()
                                return (display, info.get('number') or info.get('hash'))
                    except Exception:
                        continue
    except Exception as e:
        logger.debug(f"System: Error resolving channel name from cache: {e}")


def format_channel_label(channel_number, rxNode=1, interface_obj=None) -> str:
    """Configured Meshtastic channel name, e.g. '#1MeshHessen', or 'Kanal N'."""
    if channel_number is None:
        return "?"
    try:
        ch = int(channel_number)
    except (TypeError, ValueError):
        return str(channel_number)
    res = resolve_channel_name(ch, rxNode, interface_obj)
    if res and res[0] and str(res[0]).strip():
        name = str(res[0]).strip()
        if name.lower() != "unknown" and name != f"Channel{ch}":
            return name
    return f"Kanal {ch}"


def format_channel_log(channel_number, rxNode=1, interface_obj=None) -> str:
    """
    Log token: Channel:1|#1MeshHessen (index + name) or Channel:1 if unnamed.
    Parser-friendly; human-readable in meshbot.log.
    """
    if channel_number is None:
        return "Channel:?"
    try:
        ch = int(channel_number)
    except (TypeError, ValueError):
        return f"Channel:{channel_number}"
    label = format_channel_label(ch, rxNode, interface_obj)
    if label == f"Kanal {ch}":
        return f"Channel:{ch}"
    safe = label.replace("|", "/")
    return f"Channel:{ch}|{safe}"


def parse_channel_log_field(field: str, rxNode=1):
    """
    Parse Channel: token from logs. Returns (channel_index, display_label).
    Supports Channel:1, Channel:1|#1MeshHessen, Channel: 1 (legacy).
    """
    if field is None:
        return None, "?"
    raw = str(field).strip()
    if not raw.lower().startswith("channel:"):
        raw = f"Channel:{raw}"
    body = raw.split(":", 1)[1].strip()
    if "|" in body:
        num_s, name = body.split("|", 1)
        try:
            return int(num_s), name.strip()
        except ValueError:
            return None, name.strip()
    if body.isdigit():
        ch = int(body)
        return ch, format_channel_label(ch, rxNode)
    # name-only (new logs with named channel only)
    cached = build_channel_cache()
    for device in cached:
        if rxNode and device.get("interface_id") != rxNode:
            continue
        for chan_name, info in (device.get("channels") or {}).items():
            if chan_name == body and isinstance(info, dict) and info.get("number") is not None:
                return int(info["number"]), body
    return None, body


def cleanup_memory():
    """Clean up memory by limiting list sizes and removing stale entries"""
    global cmdHistory, seenNodes, multiPingList, waitingXroom
    current_time = time.time()
    
    try:
        # Limit cmdHistory size
        if 'cmdHistory' in globals() and len(cmdHistory) > MAX_CMD_HISTORY:
            cmdHistory = cmdHistory[-(MAX_CMD_HISTORY - 50):] # keep the most recent 50 entries
            logger.debug(f"System: Trimmed cmdHistory to {len(cmdHistory)} entries")
        
        # limit waitingXroom size by time
        if 'waitingXroom' in globals():
            initial_count = len(waitingXroom)
            to_delete = [key for key, (_, _, ts) in waitingXroom.items() if current_time - ts.timestamp() > xCmd2factor_timeout]
            for key in to_delete:
                del waitingXroom[key]
            cleaned_count = initial_count - len(waitingXroom)
            if cleaned_count > 0:
                logger.debug(f"System: Cleaned up {cleaned_count} stale entries from waitingXroom")

        # Clean up old seenNodes entries
        if 'seenNodes' in globals():
            initial_count = len(seenNodes)
            if len(seenNodes) > MAX_SEEN_NODES:
                # cut the list in half if it exceeds max size
                seenNodes = seenNodes[-(MAX_SEEN_NODES // 2):]
                logger.warning(f"System: Trimmed seenNodes to {len(seenNodes)} entries due to size limit of {MAX_SEEN_NODES}")
        
        # # Clean up multiPingList of completed or stale entries
        # if 'multiPingList' in globals():
        #     multiPingList[:] = [ping for ping in multiPingList
        #                       if ping.get('message_from_id', 0) != 0 and
        #                       ping.get('count', 0) > 0]

        # Clean up stale entries from cmd rate tracker
        from modules.cmd_throttle import cleanup_throttle_state

        cleanup_throttle_state(current_time)

        # Clean up stale nodeDB entries (only when >1000 and older than 60 days)
        _ndb.cleanup_nodedb()

    except Exception as e:
        logger.error(f"System: Error during memory cleanup: {e}")

def decimal_to_hex(decimal_number):
    return f"!{decimal_number:08x}"


def mesh_hops_consumed(hop_away: int, hop_start: int, hop_limit: int) -> int:
    """Mesh hops from packet hop metadata (hop_start − hop_limit + hopsAway)."""
    if hop_limit > 0 and hop_start >= hop_limit:
        return hop_away + (hop_start - hop_limit)
    if hop_limit > 0 and hop_start < hop_limit:
        return hop_away + (hop_limit - hop_start)
    return hop_away


_TRACE_HOP_CACHE: dict[int, tuple[int, float]] = {}
_TRACE_HOP_CACHE_TTL = 86400.0

# Hop counts learned from packets with usable hopStart/hopLimit (survives MQTT
# copies that arrive with hopStart == hopLimit and overwrite NodeDB hopsAway to 0).
_PACKET_HOP_CACHE: dict[int, tuple[int, float]] = {}
_PACKET_HOP_CACHE_TTL = 86400.0
_HOP_CACHE_PATH = "data/hop_cache.json"
_hop_cache_loaded = False
_hop_cache_dirty = False


def _load_hop_caches() -> None:
    global _hop_cache_loaded
    if _hop_cache_loaded:
        return
    _hop_cache_loaded = True
    try:
        path = path_in_repo(_HOP_CACHE_PATH)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return
    if not isinstance(data, dict):
        return
    now = time.time()
    for nid, entry in (data.get("packet") or {}).items():
        try:
            hops = int(entry.get("hops") or 0)
            ts = float(entry.get("ts") or 0)
            if hops > 0 and now - ts <= _PACKET_HOP_CACHE_TTL:
                _PACKET_HOP_CACHE[int(nid)] = (hops, ts)
        except (TypeError, ValueError, AttributeError):
            continue
    for nid, entry in (data.get("trace") or {}).items():
        try:
            hops = int(entry.get("hops") or 0)
            ts = float(entry.get("ts") or 0)
            if hops > 0 and now - ts <= _TRACE_HOP_CACHE_TTL:
                _TRACE_HOP_CACHE[int(nid)] = (hops, ts)
        except (TypeError, ValueError, AttributeError):
            continue


def _save_hop_caches() -> None:
    global _hop_cache_dirty
    if not _hop_cache_dirty:
        return
    try:
        path = path_in_repo(_HOP_CACHE_PATH)
        ensure_parent_dir(path)
        payload = {
            "packet": {
                str(nid): {"hops": hops, "ts": ts}
                for nid, (hops, ts) in _PACKET_HOP_CACHE.items()
            },
            "trace": {
                str(nid): {"hops": hops, "ts": ts}
                for nid, (hops, ts) in _TRACE_HOP_CACHE.items()
            },
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        _hop_cache_dirty = False
    except Exception as exc:
        logger.debug(f"System: hop cache save failed: {exc}")


def record_mesh_hops_from_trace(node_id: int, hops: int) -> None:
    """Remember mesh hop count from a successful traceroute (for ping QSL fallback)."""
    global _hop_cache_dirty
    _load_hop_caches()
    try:
        hops_i = int(hops)
        node_i = int(node_id)
    except (TypeError, ValueError):
        return
    if hops_i <= 0:
        return
    now = time.time()
    _TRACE_HOP_CACHE[node_i] = (hops_i, now)
    # Keep the shared hop cache warm so !test matches app NodeDB hopsAway sooner.
    _PACKET_HOP_CACHE[node_i] = (hops_i, now)
    _hop_cache_dirty = True
    try:
        _ndb.update_node(node_i, hops_away=hops_i)
        _ndb.save_nodedb()
    except Exception:
        pass
    _save_hop_caches()


def mesh_hops_from_trace_cache(node_id: int, ttl: float = _TRACE_HOP_CACHE_TTL) -> int | None:
    _load_hop_caches()
    entry = _TRACE_HOP_CACHE.get(int(node_id))
    if not entry:
        return None
    hops, ts = entry
    if time.time() - ts > ttl:
        _TRACE_HOP_CACHE.pop(int(node_id), None)
        return None
    return hops if hops > 0 else None


def record_mesh_hops_from_packet(node_id: int, hops: int) -> None:
    """Remember hop count from a packet with hopStart > hopLimit (or hopsAway > 0)."""
    global _hop_cache_dirty
    _load_hop_caches()
    try:
        hops_i = int(hops)
        node_i = int(node_id)
    except (TypeError, ValueError):
        return
    if hops_i <= 0:
        return
    prev = _PACKET_HOP_CACHE.get(node_i)
    _PACKET_HOP_CACHE[node_i] = (hops_i, time.time())
    _hop_cache_dirty = True
    try:
        _ndb.update_node(node_i, hops_away=hops_i)
    except Exception:
        pass
    # Persist when value changes or first seen for this node.
    if not prev or prev[0] != hops_i:
        try:
            _ndb.save_nodedb()
        except Exception:
            pass
        _save_hop_caches()


def mesh_hops_from_packet_cache(
    node_id: int, ttl: float = _PACKET_HOP_CACHE_TTL
) -> int | None:
    _load_hop_caches()
    entry = _PACKET_HOP_CACHE.get(int(node_id))
    if not entry:
        return None
    hops, ts = entry
    if time.time() - ts > ttl:
        _PACKET_HOP_CACHE.pop(int(node_id), None)
        return None
    return hops if hops > 0 else None


def mesh_hops_from_persistent_nodedb(node_id: int) -> int | None:
    """Positive hopsAway from data/nodedb.json (survives interface NodeDB resets to 0)."""
    try:
        _ndb._ensure_nodedb_loaded()
        hops = _ndb.get_node_hops_away(int(node_id))
        return hops if hops > 0 else None
    except Exception:
        return None


def _interface_node(node_id: int, node_int: int = 1) -> dict | None:
    interface = globals().get(f"interface{node_int}")
    if interface is None:
        return None
    node = None
    nodes_by_num = getattr(interface, "nodesByNum", None)
    if isinstance(nodes_by_num, dict):
        node = nodes_by_num.get(node_id)
    if node is None:
        try:
            for candidate in interface.nodes.values():
                if node_id == candidate.get("num"):
                    node = candidate
                    break
        except Exception:
            return None
    return node or None


def mesh_hops_from_nodedb(
    node_id: int,
    node_int: int = 1,
    *,
    mqtt_hints: bool = False,
) -> int | None:
    """hopsAway from interface NodeDB; optional SNR hint only for tunneled (MQTT) setups."""
    node = _interface_node(node_id, node_int)
    if not node:
        return None
    hops = node.get("hopsAway")
    if hops is not None:
        try:
            hops_i = int(hops)
            if hops_i > 0:
                return hops_i
        except (TypeError, ValueError):
            pass
    if not mqtt_hints:
        return None
    # noradio + MQTT: hopsAway is often 0; SNR on the node means a gateway heard them on LoRa.
    snr = node.get("snr")
    if snr is not None:
        try:
            snr_f = float(snr)
            if snr_f not in (0.0, -128.0):
                return 1
        except (TypeError, ValueError):
            pass
    return None


_RF_INTERFACE_TYPES = frozenset({"serial", "ble", "usb"})


def interface_has_local_rf(node_int: int = 1) -> bool:
    """True when this interface uses a local LoRa radio (serial/BLE), not TCP/MQTT-only."""
    t = (globals().get(f"interface{node_int}_type") or "serial").strip().lower()
    return t in _RF_INTERFACE_TYPES


def is_tunneled_mesh_packet(packet: dict, transport_mechanism: str) -> bool:
    """Packet's last hop into *this* node was MQTT/UDP — not local LoRa RX.

    Do not treat MeshPacket.via_mqtt alone as tunneled: that flag means MQTT
    appeared somewhere on the path and can still be set on TRANSPORT_LORA receives.
    """
    tm = str(transport_mechanism or "").lower()
    if "mqtt" in tm:
        return True
    if "udp" in tm:
        return True
    # Legacy / incomplete packets without transport_mechanism: via_mqtt is the only hint.
    if not tm or tm in ("unknown", "internal", "transport_internal", "0"):
        from modules.link_status import packet_crossed_mqtt

        return packet_crossed_mqtt(packet)
    return False


def transport_label_for_packet(packet: dict, transport_mechanism: str) -> str | None:
    """Display label for QSL hop line: MQTT, Gateway, FunkMQTT, or None (= pure LoRa)."""
    tm = str(transport_mechanism or "").lower()
    if "udp" in tm:
        return "Gateway"
    if is_tunneled_mesh_packet(packet, transport_mechanism):
        return "MQTT"
    from modules.link_status import packet_crossed_mqtt

    # Last hop Funk, but ViaMQTT bit set → path crossed an MQTT bridge earlier.
    if packet_crossed_mqtt(packet):
        return "FunkMQTT"
    return None


def resolve_mesh_hop_count(
    message_from_id: int,
    node_int: int,
    hop_away: int,
    hop_start: int,
    hop_limit: int,
    packet: dict,
    transport_mechanism: str,
) -> tuple[int, str]:
    """
    Mesh hop count for ping/QSL display.

    Local RF (serial/BLE): packet metadata only — accurate when a radio is connected.
    Tunneled (MQTT/Gateway/TCP meshtasticd): when hopStart==hopLimit (often 0 via MQTT),
    prefer NodeDB hopsAway / learned hop cache — same idea as the app node list — before
    falling back to traceroute cache.
    """
    hop_count = mesh_hops_consumed(hop_away, hop_start, hop_limit)
    if hop_count > 0:
        record_mesh_hops_from_packet(message_from_id, hop_count)
        return hop_count, "packet"

    tunneled = is_tunneled_mesh_packet(packet, transport_mechanism)
    if not tunneled:
        return hop_count, "direct-lora"

    import modules.settings as st

    if not getattr(st, "mqtt_hop_fallbacks", True):
        return hop_count, "tunneled-strict"

    # Prefer NodeDB hopsAway first (what the Meshtastic app shows for the node),
    # then our persistent nodedb / cache of earlier packets with hopStart > hopLimit.
    ndb_hops = mesh_hops_from_nodedb(message_from_id, node_int, mqtt_hints=False)
    if ndb_hops is not None and ndb_hops > 0:
        record_mesh_hops_from_packet(message_from_id, ndb_hops)
        return ndb_hops, "nodedb"

    persistent_hops = mesh_hops_from_persistent_nodedb(message_from_id)
    if persistent_hops is not None and persistent_hops > 0:
        return persistent_hops, "nodedb-file"

    cached_hops = mesh_hops_from_packet_cache(message_from_id)
    if cached_hops is not None and cached_hops > 0:
        return cached_hops, "packet-cache"

    # Soft MQTT hints (SNR → 1) only after real hopsAway / learned cache miss.
    ndb_hint = mesh_hops_from_nodedb(message_from_id, node_int, mqtt_hints=True)
    if ndb_hint is not None and ndb_hint > 0:
        return ndb_hint, "nodedb-hint"

    trace_hops = mesh_hops_from_trace_cache(message_from_id)
    if trace_hops is not None and trace_hops > 0:
        return trace_hops, "trace-cache"

    if packet.get("relayNode") is not None:
        return 1, "relay"

    if packet.get("rxSnr") or packet.get("rxRssi"):
        try:
            snr = float(packet.get("rxSnr") or 0)
            if snr not in (0.0, -128.0):
                return 1, "rx-snr"
        except (TypeError, ValueError):
            pass

    return hop_count, "tunneled-none"


def mesh_hops_for_mqtt_sender(
    message_from_id: int,
    node_int: int,
    hop_away: int,
    hop_start: int,
    hop_limit: int,
    packet: dict,
) -> int:
    """Deprecated alias — use resolve_mesh_hop_count()."""
    tm = str(
        packet.get("transport_mechanism")
        or packet.get("transportMechanism")
        or (packet.get("decoded") or {}).get("transport_mechanism")
        or ""
    )
    hop_count, _ = resolve_mesh_hop_count(
        message_from_id, node_int, hop_away, hop_start, hop_limit, packet, tm
    )
    return hop_count


def bot_position_for_output():
    """Konfigurierte Bot-Position für Funkantworten.

    Mit [location] fuzzConfigLocation = True auf 2 Dezimalstellen gerundet (rund 1 km), damit
    Ort und Locator in jeder Ping-Antwort den Standort nicht genauer verraten.
    """
    lat, lon = float(latitudeValue), float(longitudeValue)
    if fuzz_config_location:
        lat, lon = round(lat, 2), round(lon, 2)
    return lat, lon


def sentry_distance_text(distance) -> str:
    """Entfernung für Sentry-Meldungen; mit fuzzConfigLocation auf 100 m gerundet (keine Trilateration)."""
    if not fuzz_config_location:
        return f"{distance}m"
    try:
        return f"~{max(100, int(round(float(distance) / 100.0)) * 100)}m"
    except (TypeError, ValueError):
        return "?m"


def bot_place_name() -> str:
    if location_enabled:
        try:
            from modules.locationdata import get_place_name

            return get_place_name(*bot_position_for_output())
        except Exception:
            pass
    return "Meshhessen"


def bot_maidenhead() -> str:
    """Maidenhead grid of the bot position (e.g. JO40AA)."""
    try:
        import maidenhead as mh

        grid = mh.to_maiden(*bot_position_for_output())
        return str(grid or "").strip().upper()[:10]
    except Exception:
        return ""


_PING_TITLE = {
    "ping": ("🏓", "Ping"),
    "ack": ("✋", "ACK"),
    "cq": ("📡", "CQ"),
    "qsl": ("✅", "QSL"),
}


def _fmt_rf_signal(snr, rssi) -> str:
    """SNR / RSSI for LoRa replies; skip empty or sentinel values."""
    parts: list[str] = []
    try:
        sv = float(snr)
        if sv not in (0.0, -128.0):
            parts.append(f"SNR {sv:.1f}".rstrip("0").rstrip("."))
    except (TypeError, ValueError):
        pass
    try:
        rv = float(rssi)
        if rv != 0.0:
            iv = int(round(rv))
            parts.append(f"RSSI {iv}")
    except (TypeError, ValueError):
        pass
    return " · ".join(parts)


def format_test_reply(message_from_id, deviceID, hop: str, snr=None, rssi=None) -> str:
    """`test` reply: sender, bot place + Maidenhead, MQTT/Funk + hops, optional SNR/RSSI."""
    long_name = get_name_from_number(message_from_id, "long", deviceID)
    if not long_name or str(long_name).startswith("!"):
        long_name = get_name_from_number(message_from_id, "short", deviceID)
    return build_test_reply(long_name, bot_place_name(), bot_maidenhead(), hop, snr, rssi)


def _ping_signal_line(hop: str, snr=None, rssi=None) -> str:
    hop_n, link = _parse_hop_info(hop)
    if link == "MQTT":
        if hop_n is None or hop_n == 0:
            return "☁️ über MQTT"
        return f"☁️ über MQTT · {_hop_count_label(hop_n)}"
    hop_s = (hop or "").strip()
    if "GATEWAY" in hop_s.upper() or hop_s.startswith("Gateway"):
        if hop_n is None or hop_n == 0:
            return "☁️ über Gateway"
        return f"☁️ über Gateway · {_hop_count_label(hop_n)}"
    if hop_n is None:
        hop_txt = "? Hops"
    elif hop_n == 0:
        hop_txt = "direkt"
    else:
        hop_txt = _hop_count_label(hop_n)
    sig = _fmt_rf_signal(snr, rssi)
    path = f"{hop_txt} · 📡 Funk & ☁️ MQTT" if link == "LoRa+MQTT" else hop_txt
    if sig:
        return f"📶 {sig} · {path}"
    return f"📶 {path}"


def format_ping_qsl_response(
    message_from_id,
    deviceID,
    hop: str,
    keyword: str = "ping",
    snr=None,
    rssi=None,
) -> str:
    """Heard-confirmation: title, place, then RF signal or MQTT hops."""
    long_name = get_name_from_number(message_from_id, "long", deviceID)
    if not long_name or str(long_name).startswith("!"):
        long_name = get_name_from_number(message_from_id, "short", deviceID)
    key = (keyword or "ping").strip().lower()
    emoji, title = _PING_TITLE.get(key, ("🏓", (keyword or "Ping").strip() or "Ping"))
    place = bot_place_name()
    grid = bot_maidenhead()
    loc = f"{place} {grid}".strip() if grid else place
    return (
        f"{emoji} {title} von {long_name}\n"
        f"✅ vom Hessenbot in {loc} gehört\n"
        f"{_ping_signal_line(hop, snr, rssi)}"
    )


def get_name_from_number(number, type='long', nodeInt=1):
    interface = globals().get(f'interface{nodeInt}')
    if interface is not None:
        try:
            # nodesByNum is keyed by node number → O(1); fall back to a scan if
            # it's missing (older lib) or the node isn't indexed yet.
            node = None
            nodes_by_num = getattr(interface, 'nodesByNum', None)
            if isinstance(nodes_by_num, dict):
                node = nodes_by_num.get(number)
            if node is None:
                for candidate in interface.nodes.values():
                    if number == candidate['num']:
                        node = candidate
                        break
            if node is not None:
                user = node.get('user') or {}
                long_n = (user.get('longName') or '').strip()
                short_n = (user.get('shortName') or '').strip()
                # opportunistically keep nodeDB warm (never clear known names
                # with empty stub user blocks after a text-only packet)
                _ndb.update_node(number,
                                 long_name=long_n or None,
                                 short_name=short_n or None,
                                 public_key=user.get('publicKey') or None)
                live = long_n if type == 'long' else short_n
                if live:
                    return live
                # Live NodeDB stub without names → fall through to persistent DB
        except Exception:
            pass

    # interface missing, node absent, or live names empty — try persistent nodeDB
    _ndb._ensure_nodedb_loaded()
    if type == 'long':
        cached = _ndb.get_node_long_name(number)
    else:
        cached = _ndb.get_node_short_name(number)
    if cached:
        return cached
    # Prefer the other name field before hex fallback
    alt = (
        _ndb.get_node_short_name(number)
        if type == 'long'
        else _ndb.get_node_long_name(number)
    )
    if alt:
        return alt

    return str(decimal_to_hex(number))


def format_dm_peer_for_log(node_id, nodeInt=1) -> str:
    """Long name plus [!hex] so Mesh-DM UI can thread by stable node id."""
    name = get_name_from_number(node_id, "long", nodeInt)
    try:
        hex_id = f"!{int(node_id):08x}"
    except (TypeError, ValueError):
        hex_id = str(decimal_to_hex(node_id))
    if str(name).strip().lower() == hex_id.lower():
        return f"[{hex_id}]"
    return f"{name} [{hex_id}]"


def get_num_from_short_name(short_name, nodeInt=1):
    # First, search the specified interface
    interface = globals()[f'interface{nodeInt}']
    logger.debug(f"System: Checking Node Number from Short Name: {short_name} on Device: {nodeInt}")
    for node in interface.nodes.values():
        if short_name == node['user']['shortName'] or str(short_name).lower() == node['user']['shortName'].lower():
            return node['num']

    # If not found, search all other enabled interfaces
    for iface_num in range(1, 10):
        if iface_num == nodeInt:
            continue
        if globals().get(f'interface{iface_num}_enabled'):
            other_interface = globals().get(f'interface{iface_num}')
            for node in other_interface.nodes.values():
                if short_name == node['user']['shortName'] or str(short_name).lower() == node['user']['shortName'].lower():
                    logger.debug(f"System: Found Device:{iface_num} Node:{node['user']['shortName']}")
                    return node['num']

    # !hex node IDs
    if str(short_name).startswith("!"):
        try:
            return int(short_name[1:], 16)
        except Exception:
            pass

    return 0


def _enabled_interface_order(preferred: int = 1):
    """Interface indices to search (preferred first)."""
    order = []
    if globals().get(f"interface{preferred}_enabled"):
        order.append(preferred)
    for i in range(1, 10):
        if i != preferred and globals().get(f"interface{i}_enabled"):
            order.append(i)
    return order or [preferred]


def resolve_mesh_node_target(message, nodeInt=1, default_id=None):
    """
    Parse a node reference from a command message (short name, decimal id, !hex).
    Returns (node_id, error_message). node_id is 0 if unresolved.
    """
    parts = (message or "").strip().split(maxsplit=1)
    token = parts[1].strip() if len(parts) > 1 else ""
    if not token:
        if default_id is not None:
            try:
                return int(default_id), None
            except (TypeError, ValueError):
                return 0, "Ungültige Knoten-ID."
        return 0, "Bitte Kurzname, Dezimal-ID oder !xxxxxxxx angeben."

    if token.startswith("!") and len(token) == 9:
        try:
            return int(token[1:], 16), None
        except ValueError:
            return 0, "Ungültige !hex Node-ID."

    if token.isdigit():
        return int(token), None

    nid = get_num_from_short_name(token, nodeInt)
    if nid:
        return nid, None
    return 0, f"Knoten '{token}' nicht in der NodeDB."


def parse_user_number(text: str) -> int | None:
    """Parse a numeric ID from user text, tolerating help-style prefixes like ``Nr`` / ``Nr.``.

    Examples: ``14``, ``Nr 1``, ``Nr. 1``, ``#14`` → ``14``. Returns ``None`` if not parseable.
    """
    s = (text or "").strip()
    if not s:
        return None
    if s.startswith("#"):
        s = s[1:].strip()
    lower = s.lower()
    if lower.startswith("nr."):
        s = s[3:].strip()
    elif lower.startswith("nr"):
        rest = s[2:].lstrip(".: \t")
        if rest:
            s = rest
        else:
            return None
    token = s.split()[0] if s.split() else s
    try:
        return int(token)
    except ValueError:
        return None


def _ensure_mesh_map_positions_loaded() -> None:
    """If mesh map URL is enabled and we have no snapshot yet, fetch once (uses HTTP cache)."""
    if not globals().get("leaderboard_mesh_map_enabled"):
        return
    if mesh_map_node_positions:
        return
    remote = fetch_leaderboard_mesh_map_nodes_cached()
    if isinstance(remote, dict):
        merge_leaderboard_from_mesh_map_nodes(remote, time.time())


def _parse_altitude_m(value) -> float | None:
    if value is None:
        return None
    try:
        alt = float(value)
    except (TypeError, ValueError):
        return None
    if alt <= 0:
        return None
    return alt


def get_node_altitude_m(nodeID, nodeInt=1) -> float | None:
    """Übertragene Höhe (m) aus NodeDB, positionMetadata oder Mesh-Karte."""
    _ensure_mesh_map_positions_loaded()
    for iface_num in _enabled_interface_order(nodeInt):
        interface = globals().get(f"interface{iface_num}")
        if interface is None or not getattr(interface, "nodes", None):
            continue
        for node in interface.nodes.values():
            if nodeID != node.get("num"):
                continue
            pos = node.get("position")
            if isinstance(pos, dict):
                alt = _parse_altitude_m(pos.get("altitude"))
                if alt is not None:
                    return alt
    meta = positionMetadata.get(nodeID) if isinstance(positionMetadata, dict) else None
    if meta:
        alt = _parse_altitude_m(meta.get("altitude"))
        if alt is not None:
            return alt
    snap = mesh_map_node_positions.get(int(nodeID))
    if snap:
        alt = _parse_altitude_m(snap.get("altitude"))
        if alt is not None:
            return alt
    return None


def format_node_altitude_line(alt_m: float) -> str:
    """Eine Zeile für Mesh-Antworten (!loc, !whereami, …)."""
    if use_metric:
        return f"⛰️{int(round(alt_m))} m MSL"
    return f"⛰️{int(round(alt_m * 3.28084))} ft MSL"


def _apply_mesh_map_position_to_info(info: dict, nodeID: int, round_digits: int) -> None:
    snap = mesh_map_node_positions.get(int(nodeID))
    if snap:
        alt = _parse_altitude_m(snap.get("altitude"))
        if alt is not None and info.get("altitude") is None:
            info["altitude"] = alt
    if info.get("lat") is not None:
        return
    if not snap:
        return
    lat = float(snap["lat"])
    lon = float(snap["lon"])
    if fuzzItAll:
        lat = round(lat, round_digits)
        lon = round(lon, round_digits)
    info["from_mesh_map"] = True
    info["lat"] = lat
    info["lon"] = lon


def get_mesh_node_position_info(nodeID, nodeInt=1, round_digits=2):
    """
    Look up a node across enabled interfaces.
    Returns dict: in_db, from_gps, from_mesh_map, lat, lon, altitude (m|None),
    last_heard (str|None), iface (int|None).
    """
    _ensure_mesh_map_positions_loaded()
    info = {
        "in_db": False,
        "from_gps": False,
        "from_mesh_map": False,
        "lat": None,
        "lon": None,
        "altitude": None,
        "last_heard": None,
        "iface": None,
    }
    for iface_num in _enabled_interface_order(nodeInt):
        interface = globals().get(f"interface{iface_num}")
        if interface is None or not getattr(interface, "nodes", None):
            continue
        for node in interface.nodes.values():
            if nodeID != node.get("num"):
                continue
            info["in_db"] = True
            info["iface"] = iface_num
            lh = node.get("lastHeard") or 0
            if lh:
                try:
                    info["last_heard"] = time.strftime("%m-%d %H:%M", time.localtime(lh))
                except (OSError, OverflowError, TypeError):
                    info["last_heard"] = None
            pos = node.get("position")
            if (
                pos
                and isinstance(pos, dict)
                and pos.get("latitude") is not None
                and pos.get("longitude") is not None
                and _position_is_fresh(node, pos)
            ):
                try:
                    lat = float(pos["latitude"])
                    lon = float(pos["longitude"])
                    if fuzzItAll:
                        lat = round(lat, round_digits)
                        lon = round(lon, round_digits)
                    info["from_gps"] = True
                    info["lat"] = lat
                    info["lon"] = lon
                    alt = _parse_altitude_m(pos.get("altitude"))
                    if alt is not None:
                        info["altitude"] = alt
                except (TypeError, ValueError) as e:
                    logger.warning(f"System: Error reading position for node {nodeID}: {e}")
            if info.get("altitude") is None:
                meta = positionMetadata.get(nodeID) if isinstance(positionMetadata, dict) else None
                if meta:
                    alt = _parse_altitude_m(meta.get("altitude"))
                    if alt is not None:
                        info["altitude"] = alt
            _apply_mesh_map_position_to_info(info, nodeID, round_digits)
            return info
    _apply_mesh_map_position_to_info(info, nodeID, round_digits)
    if info.get("altitude") is None:
        meta = positionMetadata.get(nodeID) if isinstance(positionMetadata, dict) else None
        if meta:
            alt = _parse_altitude_m(meta.get("altitude"))
            if alt is not None:
                info["altitude"] = alt
    return info

def get_node_list(nodeInt=1):
    interface = globals()[f'interface{nodeInt}']
    # Get a list of nodes on the device
    node_list = ""
    node_list1 = []
    node_list2 = []
    short_node_list = []
    last_heard = 0
    if interface.nodes:
        for node in interface.nodes.values():
            # ignore own
            if all(node['num'] != globals().get(f'myNodeNum{i}') for i in range(1, 10)):
                node_name = get_name_from_number(node['num'], 'short', nodeInt)
                snr = node.get('snr', 0)

                # issue where lastHeard is not always present
                last_heard = node.get('lastHeard', 0)
                
                # make a list of nodes with last heard time and SNR
                item = (node_name, last_heard, snr)
                node_list1.append(item)
    else:
        logger.warning(f"System: No nodes found")
        return ERROR_FETCHING_DATA
    
    try:
        #print (f"Node List: {node_list1[:5]}\n")
        node_list1.sort(key=lambda x: x[1] if x[1] is not None else 0, reverse=True)
        #print (f"Node List: {node_list1[:5]}\n")
        if multiple_interface:
            logger.debug(f"System: FIX ME line 327 Multiple Interface Node List")
            node_list2.sort(key=lambda x: x[1] if x[1] is not None else 0, reverse=True)
    except Exception as e:
        logger.error(f"System: Error sorting node list: {e}")
        logger.debug(f"Node List1: {node_list1[:5]}\n")
        if multiple_interface:
            logger.debug(f"FIX ME MULTI INTERFACE Node List2: {node_list2[:5]}\n")
        node_list = ERROR_FETCHING_DATA

    try:
        # make a nice list for the user
        for x in node_list1[:SITREP_NODE_COUNT]:
            short_node_list.append(f"{x[0]} SNR:{x[2]}")
        for x in node_list2[:SITREP_NODE_COUNT]:
            short_node_list.append(f"{x[0]} SNR:{x[2]}")

        for x in short_node_list:
            if x != "" and x != '\n':
                node_list += x + "\n"
    except Exception as e:
        logger.error(f"System: Error creating node list: {e}")
        node_list = ERROR_FETCHING_DATA
    
    return node_list

# Max age for a NodeDB position packet to count as "current" (24h).
NODE_POSITION_MAX_AGE_SEC = 86400


def _position_is_fresh(node: dict, pos: dict, max_age_sec: int = NODE_POSITION_MAX_AGE_SEC) -> bool:
    """True if the node's position packet is not older than max_age_sec.

    Uses the position's own ``time`` field; only when the position carries no
    timestamp does it fall back to the node's ``lastHeard``. If neither timestamp
    is available the position is accepted (we cannot prove it is stale, and the
    node is present in the live NodeDB).
    """
    ts = 0
    if isinstance(pos, dict):
        try:
            ts = int(pos.get("time") or 0)
        except (TypeError, ValueError):
            ts = 0
    if ts <= 0:
        try:
            ts = int(node.get("lastHeard") or 0)
        except (TypeError, ValueError):
            ts = 0
    if ts <= 0:
        return True
    return (time.time() - ts) <= max_age_sec


def _nodedb_fresh_position(nodeID, nodeInt, round_digits):
    """Return (lat, lon, alt_m|None) from the live NodeDB when the node has a
    position that is not older than 24h, else None.

    Searches the preferred interface first, then other enabled interfaces. A node
    that is found but has no usable / stale position returns None so the caller
    falls through to the mesh map and finally the bot location.
    """
    for iface_num in _enabled_interface_order(nodeInt):
        interface = globals().get(f"interface{iface_num}")
        if interface is None or not getattr(interface, "nodes", None):
            continue
        for node in interface.nodes.values():
            if nodeID != node.get("num"):
                continue
            pos = node.get("position")
            if not (
                isinstance(pos, dict)
                and pos.get("latitude") is not None
                and pos.get("longitude") is not None
            ):
                return None
            if not _position_is_fresh(node, pos):
                return None
            try:
                lat = float(pos["latitude"])
                lon = float(pos["longitude"])
            except (TypeError, ValueError) as e:
                logger.warning(f"System: Error processing position for node {nodeID}: {e}")
                return None
            if fuzzItAll:
                lat = round(lat, round_digits)
                lon = round(lon, round_digits)
            return (lat, lon, _parse_altitude_m(pos.get("altitude")))
    return None


def get_node_location(nodeID, nodeInt=1, channel=0, round_digits=2):
    """
    Returns [latitude, longitude] for a node, or None if unknown.
    Flow: fresh (<=24h) NodeDB position → mesh map snapshot.
    Never falls back to bot/config lat/lon.
    """
    _ensure_mesh_map_positions_loaded()

    fresh = _nodedb_fresh_position(nodeID, nodeInt, round_digits)
    if fresh:
        logger.debug(f"System: Location data for {nodeID} is {fresh[0]}, {fresh[1]}")
        return [fresh[0], fresh[1]]

    snap = mesh_map_node_positions.get(int(nodeID))
    if snap:
        lat = float(snap["lat"])
        lon = float(snap["lon"])
        if fuzzItAll:
            lat = round(lat, round_digits)
            lon = round(lon, round_digits)
        return [lat, lon]

    return None


def get_node_location_with_source(nodeID, nodeInt=1, round_digits=2):
    """Returns [latitude, longitude, from_gps] or None if unknown.

    from_gps is True when the location came from a fresh NodeDB position or the mesh map.
    Never falls back to bot/config lat/lon.
    """
    _ensure_mesh_map_positions_loaded()

    fresh = _nodedb_fresh_position(nodeID, nodeInt, round_digits)
    if fresh:
        return [fresh[0], fresh[1], True]

    snap = mesh_map_node_positions.get(int(nodeID))
    if snap:
        lat = float(snap["lat"])
        lon = float(snap["lon"])
        if fuzzItAll:
            lat = round(lat, round_digits)
            lon = round(lon, round_digits)
        return [lat, lon, True]

    return None


def format_location_source_note(from_gps=None, *, source=None, label=None) -> str:
    """Clarify location origin (GPS or explicit place/coords argument)."""
    src = source
    if src is None:
        if from_gps is True:
            src = "gps"
        elif from_gps is False:
            src = "missing"
    if src in ("arg-coords", "arg-grid", "arg-place"):
        if label:
            return f"📍 Standort: {label}"
        return "📍 Standort (Angabe)"
    if src == "gps":
        return "📍 Standort bekannt"
    if src in ("bot", "missing"):
        return "📍 Standort unbekannt"
    return ""


def with_location_source_note(text: str, from_gps=None, *, source=None, label=None) -> str:
    """Append location-source note to a reply when origin is known."""
    note = format_location_source_note(from_gps, source=source, label=label)
    if not note:
        return text
    text = (text or "").rstrip()
    if not text:
        return note
    return f"{text}\n{note}"


def location_source_as_from_gps(source: str):
    """Map resolve_message_location source to legacy from_gps bool/None."""
    if source == "gps":
        return True
    if source in ("bot", "missing"):
        return False
    return None

async def get_closest_nodes(nodeInt=1,returnCount=3, channel=publicChannel):
        interface = globals()[f'interface{nodeInt}']
        node_list = []

        if interface.nodes:
            for node in interface.nodes.values():
                if 'position' in node:
                    try:
                        nodeID = node['num']
                        latitude = node['position']['latitude']
                        longitude = node['position']['longitude']

                        #lastheard time in unix time
                        lastheard = node.get('lastHeard', 0)
                        #if last heard is over 24 hours ago, ignore the node
                        if lastheard < (time.time() - 86400):
                            continue

                        # Calculate distance to node from config.ini location
                        distance = round(geopy.distance.geodesic((latitudeValue, longitudeValue), (latitude, longitude)).m, 2)
                        
                        if (distance < sentry_radius):
                            if (nodeID not in my_node_ids) and str(nodeID) not in sentryIgnoreList:
                                node_list.append({'id': nodeID, 'latitude': latitude, 'longitude': longitude, 'distance': distance})
                                
                    except Exception as e:
                        pass
                else:
                    # request location data currently blocking needs to be async
                    reqLocationEnabled = False
                    if reqLocationEnabled:
                        try:
                            logger.debug(f"System: Requesting location data for {node['id']}, lastHeard: {node.get('lastHeard', 'N/A')}")
                            # if not a interface node
                            if node['num'] in my_node_ids:
                                ignore = True
                            else:
                                # one idea is to send a ping to the node to request location data for if or when, ask again later
                                interface.sendPosition(destinationId=node['id'], wantResponse=False, channelIndex=channel)
                                # wayyy too fast async wait
                                
                                # send a traceroute request
                                interface.sendTraceRoute(destinationId=node['id'], channelIndex=channel, wantResponse=False)
                        except Exception as e:
                            logger.error(f"System: Error requesting location data for {node['id']}. Error: {e}")
            # sort by distance closest
            #node_list.sort(key=lambda x: (x['latitude']-latitudeValue)**2 + (x['longitude']-longitudeValue)**2)
            node_list.sort(key=lambda x: x['distance'])
            # return the first 3 closest nodes by default
            return node_list[:returnCount]
        else:
            logger.warning(f"System: No nodes found in closest_nodes on interface {nodeInt}")
            return ERROR_FETCHING_DATA
    
# --- Automatische Rundsendungen, die fremde Pakete auslösen (Highfly, Sentry) ----------
# Positions- und NodeInfo-Pakete lassen sich fälschen. Je Node gab es schon Sperrzeiten;
# mit wechselnden Absendern half das nicht. Deshalb zusätzlich ein Limit über alle Nodes.
AUTO_ALERT_MAX = 4                 # Meldungen je Art ...
AUTO_ALERT_WINDOW_SECONDS = 1800   # ... in 30 Minuten
SENTRY_MIN_KNOWN_SECONDS = 600     # Sentry: Node muss dem Bot so lange bekannt sein
NODE_NAME_MAX_BYTES = 40
_auto_alert_times = {}
_auto_alert_lock = threading.Lock()
_NAME_CTRL_RE = re.compile('[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029]')


def auto_alert_allowed(kind, now=None) -> bool:
    """True und Zähler erhöht, solange in den letzten 30 min weniger als 4 Meldungen dieser Art liefen."""
    now = time.time() if now is None else now
    with _auto_alert_lock:
        times = [t for t in _auto_alert_times.get(kind, []) if now - t < AUTO_ALERT_WINDOW_SECONDS]
        allowed = len(times) < AUTO_ALERT_MAX
        if allowed:
            times.append(now)
        _auto_alert_times[kind] = times
        return allowed


def clean_node_name(name, max_bytes=NODE_NAME_MAX_BYTES) -> str:
    """Node-Name für automatische Rundsendungen: ohne Steuerzeichen, eine Zeile, höchstens 40 Byte."""
    text = ' '.join(_NAME_CTRL_RE.sub(' ', str(name or '')).split())
    while _utf8_len(text) > max_bytes:
        text = text[:-1]
    return text.rstrip()


def node_known_long_enough(node_id, now=None) -> bool:
    """Sentry: nur Nodes, die die persistente NodeDB seit mindestens 10 Minuten kennt."""
    now = time.time() if now is None else now
    try:
        _ndb._ensure_nodedb_loaded()
        entry = _ndb.get_node(node_id)
        if not entry:
            _ndb.update_node(node_id)  # ab jetzt läuft die Frist
            return False
        first_seen = entry.get('firstSeen')
        if first_seen is None:
            return True  # Altbestand ohne Zeitstempel
        return (now - float(first_seen)) >= SENTRY_MIN_KNOWN_SECONDS
    except Exception as e:
        logger.debug(f"System: node_known_long_enough({node_id}) failed: {e}")
        return False


def handleFavoriteNode(nodeInt=1, nodeID=0, aor=False):
    # Add or remove a favorite node for the given interface. aor: True to add, False to remove.
    interface = globals()[f'interface{nodeInt}']
    myNodeNumber = globals().get(f'myNodeNum{nodeInt}')
    try:
        if aor:
            result = interface.getNode(myNodeNumber).setFavorite(nodeID)
            logger.info(f"System: Added {nodeID} to favorites for device {nodeInt}")
        else:
            result = interface.getNode(myNodeNumber).removeFavorite(nodeID)
            logger.info(f"System: Removed {nodeID} from favorites for device {nodeInt}")
        return result
    except Exception as e:
        logger.error(f"System: Error handling favorite node {nodeID} on device {nodeInt}: {e}")
        return None
    
def getFavoritNodes(nodeInt=1):
    interface = globals()[f'interface{nodeInt}']
    myNodeNumber = globals().get(f'myNodeNum{nodeInt}')
    favList = []
    for node in interface.getNode(myNodeNumber).favorites:
        favList.append(node)
    return favList

def handleSentinelIgnore(nodeInt=1, nodeID=0, aor=False):
    #aor is add or remove if True add, if False remove
    if aor:
        sentryIgnoreList.append(str(nodeID))
        logger.info(f"System: Added {nodeID} to sentry ignore list")
    else:
        sentryIgnoreList.remove(str(nodeID))
        logger.info(f"System: Removed {nodeID} from sentry ignore list")

# Meshtastic: höchstens DATA_PAYLOAD_LEN = 233 Byte Nutzlast je Paket. Ein Teil darüber
# löst in sendData "Data payload too big" aus. Ziel je Antwortteil: höchstens 200 Byte.
MESH_PAYLOAD_MAX_BYTES = 233
MESH_CHUNK_TARGET_BYTES = 200


def _utf8_len(text) -> int:
    return len(str(text).encode('utf-8', errors='replace'))


def chunk_byte_limit() -> int:
    """Byte-Obergrenze je Antwortteil: 200, kleiner wenn maxBuffer kleiner ist."""
    limit = MESH_CHUNK_TARGET_BYTES
    try:
        if 0 < int(maxBuffer) < limit:
            limit = int(maxBuffer)
    except (TypeError, ValueError):
        pass
    return max(limit, 16)


def _split_prefix_len(text, max_chars, max_bytes) -> int:
    """Zeichen vom Anfang von text, die in max_chars Zeichen und max_bytes Byte passen (mind. 1)."""
    count = 0
    used = 0
    for ch in text[:max_chars]:
        size = _utf8_len(ch)
        if used + size > max_bytes:
            break
        used += size
        count += 1
    return max(count, 1)


def messageChunker(message):
    message_list = []
    try:
        # Funkgrenze sind Byte, nicht Zeichen: Umlaute zählen 2, Emoji 4 Byte.
        max_bytes = chunk_byte_limit()
        if len(message) > MESSAGE_CHUNK_SIZE or _utf8_len(message) > max_bytes:
            # Split the message into parts by new lines
            parts = message.split('\n')
            for part in parts:
                part = part.strip()
                # remove empty parts
                if not part:
                    continue
                # if part is under the MESSAGE_CHUNK_SIZE, add it to the list
                if len(part) < MESSAGE_CHUNK_SIZE:
                    message_list.append(part)
                else:
                    # split the part into chunks
                    current_chunk = ''
                    sentences = []
                    sentence = ''
                    for char in part:
                        sentence += char
                        # if char in '.!?':
                        #     sentences.append(sentence.strip())
                        #     sentence = ''
                    if sentence:
                        sentences.append(sentence.strip())

                    for sentence in sentences:
                        sentence = sentence.replace('  ', ' ')
                        # remove empty sentences
                        if not sentence:
                            continue
                        # remove junk sentences and append to the previous sentence this may exceed the MESSAGE_CHUNK_SIZE by 3char
                        if len(sentence) < 4:
                            if current_chunk:
                                current_chunk += sentence
                            else:
                                current_chunk = sentence
                            continue

                        # if sentence is too long, split it by words
                        if len(current_chunk) + len(sentence) > MESSAGE_CHUNK_SIZE:
                            if current_chunk:
                                message_list.append(current_chunk)
                            current_chunk = sentence
                        else:
                            if current_chunk:
                                current_chunk += ' ' + sentence
                            else:
                                current_chunk = sentence
                    if current_chunk:
                        message_list.append(current_chunk)

            # Consolidate any adjacent messages that can fit in a single chunk.
            idx = 0
            while idx < len(message_list) - 1:
                if (
                    len(message_list[idx]) + len(message_list[idx+1]) < MESSAGE_CHUNK_SIZE
                    and _utf8_len(message_list[idx]) + _utf8_len(message_list[idx+1]) + 1 <= max_bytes
                ):
                    message_list[idx] += '\n' + message_list[idx+1]
                    del message_list[idx+1]
                else:
                    idx += 1

            # Ensure no chunk exceeds MESSAGE_CHUNK_SIZE (Zeichen) oder die Byte-Grenze;
            # getrennt wird nur zwischen Zeichen, nie mitten in einer UTF-8-Folge.
            final_message_list = []
            for chunk in message_list:
                while len(chunk) > MESSAGE_CHUNK_SIZE or _utf8_len(chunk) > max_bytes:
                    limit = _split_prefix_len(chunk, MESSAGE_CHUNK_SIZE, max_bytes)
                    # Find the last space within the chunk size limit
                    split_index = chunk.rfind(' ', 0, limit)
                    if split_index <= 0:
                        split_index = limit
                    final_message_list.append(chunk[:split_index])
                    chunk = chunk[split_index:].strip()
                if chunk:
                    final_message_list.append(chunk)

            # Calculate the total length of the message
            total_length = sum(len(chunk) for chunk in final_message_list)
            num_chunks = len(final_message_list)
            logger.debug(f"System: Splitting #chunks: {num_chunks}, Total length: {total_length}")
            return final_message_list

        return message
    except Exception as e:
        logger.warning(f"System: Exception during message chunking: {e} (message length: {len(message)})")


def dm_chunk_wants_delivery_ack(nodeid, chunk_index, want_ack_all=False, want_ack_on_dm=True):
    """True if this outbound chunk should request a mesh ACK (DM: first chunk only)."""
    if nodeid == 0:
        return bool(want_ack_all)
    return bool(want_ack_on_dm) and chunk_index == 0


def _request_nodeinfo_exchange(dest_node: int, device_id: int) -> None:
    """Send a NODEINFO_APP request to dest_node so its public key reaches meshtasticd's NodeDB."""
    try:
        interface = globals().get(f'interface{device_id}')
        if interface is None:
            return
        # portNum 4 = NODEINFO_APP; wantResponse=True tells the target to reply with its NodeInfo
        sent = interface.sendData(
            b'',
            destinationId=dest_node,
            portNum=4,
            wantAck=False,
            wantResponse=True,
        )
        _ingest_own_tx_after_send(
            sent, nodeInt=device_id, nodeid=dest_node, port="NODEINFO", want_response=1
        )
        logger.info(
            f"System: NodeInfo exchange triggered for Node:{dest_node} via Device:{device_id} "
            f"(PKI_SEND_FAIL_PUBLIC_KEY — waiting for key in NodeInfo reply)"
        )
    except Exception as e:
        logger.debug(f"System: NodeInfo exchange request failed for Node:{dest_node}: {e}")


def _log_dm_delivery_result(packet, dest_node, device_id):
    """Log mesh ACK/NAK for a DM we sent with wantAck (via Meshtastic onResponse)."""
    decoded = packet.get('decoded') or {}
    routing = decoded.get('routing') or {}
    error_reason = routing.get('errorReason', routing.get('error_reason', ''))
    request_id = decoded.get('requestId', decoded.get('request_id', packet.get('id')))
    dest_name = get_name_from_number(dest_node, 'long', device_id)
    mesh_ok = not _significant_routing_error(error_reason)
    if not mesh_ok:
        is_pki = str(error_reason).startswith('PKI_')
        try:
            from modules.dm_delivery_stats import record_dm_delivery_outcome

            record_dm_delivery_outcome(
                device_id, dest_node, success=False, is_pki=is_pki
            )
        except Exception as e:
            logger.debug(f"System: dm_delivery_stats record failed: {e}")
        pki_hint = PKI_ROUTING_ERROR_HINTS.get(error_reason, '')
        if is_pki:
            logger.warning(
                f"System: DM delivery failed (PKI) Device:{device_id} To:{dest_name} Node:{dest_node} "
                f"Reason:{error_reason} RequestId:{request_id} Guidance:{pki_hint}"
            )
            if error_reason in ('PKI_SEND_FAIL_PUBLIC_KEY', 'PKI_UNKNOWN_PUBKEY'):
                _request_nodeinfo_exchange(dest_node, device_id)
        else:
            logger.warning(
                f"System: DM delivery failed Device:{device_id} To:{dest_name} Node:{dest_node} "
                f"Reason:{error_reason} RequestId:{request_id}"
            )
    else:
        try:
            from modules.dm_delivery_stats import record_dm_delivery_outcome

            record_dm_delivery_outcome(device_id, dest_node, success=True)
        except Exception as e:
            logger.debug(f"System: dm_delivery_stats record failed: {e}")
        logger.info(
            f"System: DM delivery confirmed Device:{device_id} To:{dest_name} Node:{dest_node} "
            f"RequestId:{request_id}"
        )
    # Lagebild: ACK-Ergebnis an die TX-Observation im mesh_store heften
    try:
        from modules.mesh_store.ingest import record_ack_outcome

        record_ack_outcome(
            request_id,
            ok=mesh_ok,
            pki=(not mesh_ok) and str(error_reason).startswith('PKI_'),
        )
    except Exception as e:
        logger.debug(f"System: mesh_store ack hook failed: {e}")
    # BBS-DM Nutzer-ACK path: Node-Empfang vs. Nutzer bestätigt getrennt melden
    try:
        if bbs_enabled:
            from modules.bbstools import bbs_on_mesh_delivery_result

            bbs_on_mesh_delivery_result(dest_node, mesh_ok, device_id, request_id=request_id)
            try:
                from modules.bbs_group_dm import group_dm_on_mesh_delivery_result

                group_dm_on_mesh_delivery_result(
                    dest_node,
                    mesh_ok,
                    device_id,
                    request_id=request_id,
                )
            except Exception as ge:
                logger.debug(f"System: BBS Group-DM mesh-ACK hook failed: {ge}")
    except Exception as e:
        logger.debug(f"System: BBS mesh-ACK hook failed: {e}")


def _dm_delivery_ack_callback(dest_node, device_id):
    def _on_dm_routing_response(packet):
        _log_dm_delivery_result(packet, dest_node, device_id)
    return _on_dm_routing_response


def _ingest_own_tx_after_send(
    sent,
    *,
    nodeInt,
    nodeid=0,
    port="TEXT_MESSAGE",
    traceroute=None,
    want_response=None,
    directed_to=None,
):
    """Fail-soft TX observation after radio accepted the packet (send* return)."""
    try:
        from modules.mesh_store.ingest import ingest_own_tx

        from_id = globals().get(f"myNodeNum{nodeInt}")
        if not from_id:
            return
        peer = directed_to if directed_to else nodeid
        to_id = peer if peer else 0xFFFFFFFF
        directed = 1 if directed_to else None
        ingest_own_tx(
            from_id=int(from_id),
            to_id=int(to_id),
            port=port,
            packet_id=_extract_mesh_packet_id(sent),
            node_int=int(nodeInt),
            traceroute=traceroute,
            want_response=want_response,
            directed=directed,
        )
    except Exception as e:
        logger.debug(f"System: mesh_store TX ingest skipped: {e}")


def _extract_mesh_packet_id(packet):
    """Best-effort packet id from meshtastic sendText/sendData return value."""
    if packet is None:
        return None
    try:
        if isinstance(packet, dict):
            raw = packet.get("id", packet.get("requestId", packet.get("request_id")))
        else:
            raw = getattr(packet, "id", None)
        if raw is None:
            return None
        return int(raw)
    except (TypeError, ValueError):
        return None


# --- Sendebudget für Antworten auf Funkeingaben ------------------------------------
# Gilt nur, solange der Empfangspfad eine Nachricht bearbeitet, die der Bot beantwortet
# (set_rx_context(..., reply=True)). Rundsendungen aus Scheduler, Watchdog und
# Warnspeicher laufen in anderen Threads bzw. mit bypassChuncking und bleiben unberührt.
REPLY_CUT_SUFFIX = "… gekürzt"
_reply_tx_times = []          # Zeitstempel der Antwortpakete der letzten 60 s
_reply_budget_lock = threading.Lock()
_reply_budget_last_log = 0.0


def _reply_setting(name, default) -> int:
    import modules.settings as st

    try:
        return max(0, int(getattr(st, name, default)))
    except (TypeError, ValueError):
        return default


def cap_reply_chunks(chunks):
    """Antwort auf [messagingSettings] maxReplyChunks Teile kürzen (0 = aus); letzter Teil endet mit „… gekürzt“."""
    cap = _reply_setting("maxReplyChunks", 6)
    if cap <= 0 or len(chunks) <= cap:
        return chunks
    kept = list(chunks[:cap])
    last = str(kept[-1]).rstrip()
    max_bytes = chunk_byte_limit()
    while last and (
        len(last) + 1 + len(REPLY_CUT_SUFFIX) > MESSAGE_CHUNK_SIZE
        or _utf8_len(last) + 1 + _utf8_len(REPLY_CUT_SUFFIX) > max_bytes
    ):
        last = last[:-1]
    kept[-1] = (last.rstrip() + " " + REPLY_CUT_SUFFIX).strip()
    logger.info(f"System: Antwort von {len(chunks)} auf {cap} Teile gekürzt (maxReplyChunks)")
    return kept


def reply_budget_exhausted(now=None) -> bool:
    """True: in den letzten 60 s gingen schon maxReplyPacketsPerMin Antwortpakete raus (0 = aus)."""
    limit = _reply_setting("maxReplyPacketsPerMin", 40)
    if limit <= 0:
        return False
    now = time.time() if now is None else now
    with _reply_budget_lock:
        _reply_tx_times[:] = [t for t in _reply_tx_times if now - t < 60.0]
        return len(_reply_tx_times) >= limit


def _reply_budget_note(now=None) -> None:
    with _reply_budget_lock:
        _reply_tx_times.append(time.time() if now is None else now)


def reset_reply_budget() -> None:
    global _reply_budget_last_log
    with _reply_budget_lock:
        _reply_tx_times.clear()
    _reply_budget_last_log = 0.0


def _log_reply_budget_exhausted() -> None:
    """Höchstens eine Logzeile je Minute, solange das Budget erschöpft ist."""
    global _reply_budget_last_log
    now = time.time()
    if now - _reply_budget_last_log >= 60.0:
        _reply_budget_last_log = now
        logger.warning(
            "System: Antwortbudget erschöpft (maxReplyPacketsPerMin="
            f"{_reply_setting('maxReplyPacketsPerMin', 40)}) – Befehle bleiben vorerst unbeantwortet"
        )


def _is_budgeted_reply(bypassChuncking=False) -> bool:
    """True: dieser Sendevorgang ist eine Antwort auf Funkeingaben und zählt gegen Budget und Teilegrenze."""
    if bypassChuncking:
        return False
    ctx = get_rx_context()
    if not ctx.get("reply") or ctx.get("budget_exempt"):
        return False
    return not is_authenticated_admin()


def exempt_reply_from_budget() -> None:
    """Die laufende Nachricht vom Antwortbudget ausnehmen (Notruf-Handler)."""
    data = getattr(_rx_ctx, "data", None)
    if data:
        data["budget_exempt"] = True


def is_emergency_command(command_token) -> bool:
    """True für ein Notruf-Schlüsselwort bei eingeschaltetem [emergencyHandler]."""
    token = str(command_token or "").strip().lower().lstrip("!").rstrip("?")
    return bool(token) and token in globals().get("trap_list_emergency", ())


def _is_per_message_send_error(exc) -> bool:
    """True: der Fehler liegt an dieser Nachricht (nichts gesendet), nicht an der Verbindung."""
    if isinstance(exc, (ValueError, TypeError, UnicodeError)):
        return True
    return "payload too big" in str(exc).lower()


def _log_one_line(text) -> str:
    """Nachrichtentext für die Logzeile: Zeilenumbrüche (auch CR) als Leerzeichen."""
    return re.sub(r'[\r\n]+', ' ', str(text))


def send_message(
    message,
    ch,
    nodeid=0,
    nodeInt=1,
    bypassChuncking=False,
    reply_id=None,
    packet_ids_out=None,
    directed_to=None,
):
    # Send a message to a channel or DM
    interface = globals()[f'interface{nodeInt}']
    # Check if the message is empty
    if message == "" or message is None or len(message) == 0:
        return False

    # Antworten auf Funkeingaben: globales Paketbudget je Minute (Admins per PKI-DM ausgenommen)
    budgeted_reply = _is_budgeted_reply(bypassChuncking)
    if budgeted_reply and reply_budget_exhausted():
        _log_reply_budget_exhausted()
        return False

    try:
        def _send_with_reply(**kwargs):
            want_ack = kwargs.pop('wantAck', False)
            on_response = kwargs.pop('onResponse', None)
            on_response_ack_permitted = kwargs.pop('onResponseAckPermitted', False)

            # sendData: threaded replies, and DM delivery ACK callbacks (onResponseAckPermitted).
            if reply_id is not None or on_response is not None:
                text_payload = kwargs.pop('text', '')
                if isinstance(text_payload, str):
                    raw_payload = text_payload.encode('utf-8')
                else:
                    raw_payload = text_payload

                destination_id = kwargs.pop('destinationId', None)
                channel_index = kwargs.pop('channelIndex', ch)
                data_kwargs = {
                    # 1 == TEXT_MESSAGE_APP, required so clients render payload as chat text.
                    'portNum': 1,
                    'channelIndex': channel_index,
                    'wantAck': want_ack,
                }
                if destination_id is not None:
                    data_kwargs['destinationId'] = destination_id
                if on_response is not None:
                    data_kwargs['onResponse'] = on_response
                    data_kwargs['onResponseAckPermitted'] = on_response_ack_permitted
                if reply_id is not None:
                    return interface.sendData(raw_payload, replyId=reply_id, **data_kwargs)
                return interface.sendData(raw_payload, **data_kwargs)
            return interface.sendText(wantAck=want_ack, **kwargs)

        # Ein Teil, der an der Nachricht scheitert (zu groß, ungültige Zeichen), wird
        # verworfen; die Schnittstelle bleibt verbunden.
        dropped_chunks = 0

        def _send_chunk_or_drop(chunk_text, send_kwargs):
            nonlocal dropped_chunks
            size = _utf8_len(chunk_text)
            try:
                if size > MESH_PAYLOAD_MAX_BYTES:
                    raise ValueError(f"Data payload too big ({size} > {MESH_PAYLOAD_MAX_BYTES} bytes)")
                return True, _send_with_reply(**send_kwargs)
            except Exception as send_err:
                if not _is_per_message_send_error(send_err):
                    raise
                dropped_chunks += 1
                logger.error(
                    f"System: Nachrichtenteil verworfen ({size} Byte, Device:{nodeInt}): {send_err}"
                )
                return False, None

        # Force chunking and log if message exceeds maxBuffer
        if _utf8_len(message) > maxBuffer or _utf8_len(message) > MESH_PAYLOAD_MAX_BYTES:
            logger.debug(f"System: Message length {len(message.encode('utf-8'))} exceeds maxBuffer{maxBuffer}, forcing chunking.")
            message_list = messageChunker(message)
        elif not bypassChuncking:
            # Split the message into chunks if it exceeds the MESSAGE_CHUNK_SIZE
            message_list = messageChunker(message)
        else:
            message_list = [message]

        if isinstance(message_list, list):
            if get_rx_context().get("reply") and not bypassChuncking:
                message_list = cap_reply_chunks(message_list)
            num_chunks = len(message_list)
            for idx, m in enumerate(message_list):
                chunk_of = f"{idx + 1}/{num_chunks}"
                chunk_want_ack = dm_chunk_wants_delivery_ack(nodeid, idx, wantAck, wantAckOnDm)
                send_kwargs = {'text': m, 'channelIndex': ch, 'wantAck': chunk_want_ack}
                if nodeid != 0:
                    send_kwargs['destinationId'] = nodeid
                    if chunk_want_ack:
                        send_kwargs['onResponse'] = _dm_delivery_ack_callback(nodeid, nodeInt)
                        send_kwargs['onResponseAckPermitted'] = True
                ack_tag = CustomFormatter.red + "req.ACK " if chunk_want_ack else ""
                if nodeid == 0:
                    logger.info(
                        f"Device:{nodeInt} {format_channel_log(ch, nodeInt)} {ack_tag}"
                        f"Chunker{chunk_of} SendingChannel: {CustomFormatter.white}{_log_one_line(m)}"
                    )
                else:
                    logger.info(
                        f"Device:{nodeInt} {ack_tag}Chunker{chunk_of} Sending DM: {CustomFormatter.white}"
                        f"{_log_one_line(m)}{CustomFormatter.purple} To: {CustomFormatter.white}"
                        f"{format_dm_peer_for_log(nodeid, nodeInt)}"
                    )
                chunk_ok, sent = _send_chunk_or_drop(m, send_kwargs)
                if not chunk_ok:
                    continue
                if budgeted_reply:
                    _reply_budget_note()
                try:
                    from modules.link_status import record_outbound

                    record_outbound(nodeInt)
                except Exception:
                    pass
                _ingest_own_tx_after_send(
                    sent, nodeInt=nodeInt, nodeid=nodeid, directed_to=directed_to
                )
                if packet_ids_out is not None:
                    pid = _extract_mesh_packet_id(sent)
                    if pid is not None:
                        packet_ids_out.append(pid)

                if (idx + 1) % 4 == 0:
                    time.sleep(responseDelay + 1)
                    if (idx + 1) % 5 == 0:
                        logger.warning(f"System: throttling rate Interface{nodeInt} on {chunk_of}")
                time.sleep(splitDelay)
        else:
            chunk_want_ack = dm_chunk_wants_delivery_ack(nodeid, 0, wantAck, wantAckOnDm)
            send_kwargs = {'text': message, 'channelIndex': ch, 'wantAck': chunk_want_ack}
            if nodeid != 0:
                send_kwargs['destinationId'] = nodeid
                if chunk_want_ack:
                    send_kwargs['onResponse'] = _dm_delivery_ack_callback(nodeid, nodeInt)
                    send_kwargs['onResponseAckPermitted'] = True
            ack_tag = CustomFormatter.red + "req.ACK " if chunk_want_ack else ""
            if nodeid == 0:
                logger.info(
                    f"Device:{nodeInt} {format_channel_log(ch, nodeInt)} {ack_tag}"
                    f"SendingChannel: {CustomFormatter.white}{_log_one_line(message)}"
                )
            else:
                logger.info(
                    f"Device:{nodeInt} {ack_tag}Sending DM: {CustomFormatter.white}"
                    f"{_log_one_line(message)}{CustomFormatter.purple} To: {CustomFormatter.white}"
                    f"{format_dm_peer_for_log(nodeid, nodeInt)}"
                )
            chunk_ok, sent = _send_chunk_or_drop(message, send_kwargs)
            if not chunk_ok:
                return False
            if budgeted_reply:
                _reply_budget_note()
            try:
                from modules.link_status import record_outbound

                record_outbound(nodeInt)
            except Exception:
                pass
            _ingest_own_tx_after_send(
                sent, nodeInt=nodeInt, nodeid=nodeid, directed_to=directed_to
            )
            if packet_ids_out is not None:
                pid = _extract_mesh_packet_id(sent)
                if pid is not None:
                    packet_ids_out.append(pid)
            time.sleep(responseDelay)
        return dropped_chunks == 0
    except Exception as e:
        logger.error(f"System: Exception during send_message: {e} (message length: {len(message)})")
        mark_interface_for_retry(nodeInt, f"send_message failed: {e}")
        return False


def hop_count_emoji(hops) -> str:
    """Meshtastic-style keycap digit for hop count (0–9, clamped)."""
    keycaps = (
        "0️⃣",
        "1️⃣",
        "2️⃣",
        "3️⃣",
        "4️⃣",
        "5️⃣",
        "6️⃣",
        "7️⃣",
        "8️⃣",
        "9️⃣",
    )
    try:
        n = int(hops)
    except (TypeError, ValueError):
        n = 0
    if n < 0:
        n = 0
    if n > 9:
        n = 9
    return keycaps[n]


def send_emoji_reaction(emoji: str, channel: int, reply_to_id, nodeInt: int = 1) -> bool:
    """Send a Meshtastic tapback/reaction on a channel message (emoji + reply_id)."""
    import modules.settings as st

    interface = globals().get(f"interface{nodeInt}")
    if interface is None:
        logger.error(f"System: send_emoji_reaction — interface{nodeInt} missing")
        return False
    try:
        rid = int(reply_to_id)
    except (TypeError, ValueError):
        logger.warning(f"System: send_emoji_reaction — invalid reply_to_id={reply_to_id!r}")
        return False
    text = (emoji or getattr(st, "CHANNEL_TEST_DEFAULT_EMOJI", "📡") or "📡").strip()
    if not text:
        text = "📡"
    try:
        from meshtastic import mesh_pb2
        from meshtastic import portnums_pb2

        mesh_packet = mesh_pb2.MeshPacket()
        mesh_packet.channel = int(channel)
        mesh_packet.decoded.payload = text.encode("utf-8")
        mesh_packet.decoded.portnum = portnums_pb2.PortNum.TEXT_MESSAGE_APP
        mesh_packet.decoded.reply_id = rid
        mesh_packet.decoded.emoji = 1
        mesh_packet.id = interface._generatePacketId()
        interface._sendPacket(mesh_packet, "^all", wantAck=False)
        try:
            from modules.link_status import record_outbound

            record_outbound(nodeInt)
        except Exception:
            pass
        logger.info(
            f"Device:{nodeInt} {format_channel_log(channel, nodeInt)} "
            f"SendingReaction: {CustomFormatter.white}{text} "
            f"{CustomFormatter.purple}replyId:{CustomFormatter.white}{rid}"
        )
        time.sleep(responseDelay)
        return True
    except Exception as e:
        logger.error(f"System: send_emoji_reaction failed: {e}")
        mark_interface_for_retry(nodeInt, f"send_emoji_reaction failed: {e}")
        return False


def send_raw_bytes(nodeid, raw_bytes, nodeInt=1, channel=0, portnum=256, want_ack=True, reply_id=None):
    # Send raw bytes to a node using the Meshtastic interface.
    interface = globals()[f'interface{nodeInt}']
    try:
        send_kwargs = {
            'destinationId': nodeid,
            'portNum': portnum,
            'channelIndex': channel,
            'wantAck': want_ack,
        }
        sent = None
        if reply_id is not None:
            try:
                sent = interface.sendData(raw_bytes, replyId=reply_id, **send_kwargs)
            except TypeError:
                logger.debug("System: replyId/replyID unsupported for sendData; sending without threaded reply")
                sent = interface.sendData(raw_bytes, **send_kwargs)
        else:
            sent = interface.sendData(raw_bytes, **send_kwargs)
        try:
            from modules.link_status import record_outbound

            record_outbound(nodeInt)
        except Exception:
            pass
        _raw_port = {
            1: "TEXT_MESSAGE",
            3: "POSITION",
            4: "NODEINFO",
            70: "TRACEROUTE",
        }.get(int(portnum) if portnum is not None else -1)
        if _raw_port:
            _ingest_own_tx_after_send(sent, nodeInt=nodeInt, nodeid=nodeid, port=_raw_port)
        # Throttle the message sending to prevent spamming the device
        logger.debug(f"System: Sent raw bytes to {nodeid} on portnum {portnum} via Device{nodeInt}")
        time.sleep(responseDelay)
        return True
    except Exception as e:
        logger.error(f"System: Error sending raw bytes to {nodeid} via Device{nodeInt}: {e} bytes: {raw_bytes}")
        return False

def decode_raw_bytes(raw_bytes):
    # Decode raw bytes received from a Meshtastic device.
    try:
        decoded_message = raw_bytes.decode('utf-8', errors='ignore')
        # reminder for a synch word check or crc check if needed later
        logger.debug(f"Decoded raw bytes: {decoded_message}")
        return decoded_message
    except Exception as e:
        logger.debug(f"System: Error decoding raw bytes: {e} bytes: {raw_bytes}")
        return ""

def detect_missing_cmd_bang(msg: str):
    """If cmdBang is on: first word matches a trap but message has no leading !."""
    if not cmdBang:
        return None
    text = (msg or "").strip()
    if not text or text.startswith("!"):
        return None
    first = text.split()[0]
    token = first[:-1] if first.endswith("?") else first
    token_lower = token.lower()
    for t in trap_list:
        if t.lower() == token_lower:
            return token
    return None


def messageTrap(msg, require_bang=None):
    # Check if the message contains a trap word, this is the first filter for listning to messages
    # after this the message is passed to the command_handler in the bot.py which is switch case filter for applying word to function
    # require_bang: None → use cmdBang; False → DMs accept commands with or without leading "!".

    # Split Message on assumed words spaces m for m = msg.split(" ")
    # t in trap_list, built by the config and system.py not the user
    message_list = msg.split(" ")
    if not message_list or not message_list[0]:
        return False

    need_bang = cmdBang if require_bang is None else bool(require_bang)

    if need_bang and not message_list[0].startswith("!"):
        return False

    # Strip optional leading "!" so "!ping" and "ping" both match (DMs).
    if message_list[0].startswith("!"):
        message_list[0] = message_list[0][1:]

    for m in message_list:
        for t in trap_list:
            if not explicitCmd:
                # if word in message is in the trap list, return True
                if t.lower() == m.lower():
                    return True
            else:
                # if the index 0 of the message is a word in the trap list, return True
                if t.lower() == m.lower() and message_list.index(m) == 0:
                    return True
    # if no trap words found, run a search for near misses like ping? or cmd?
    # Mit explicitCmd gilt das wie oben nur für das erste Wort: sonst ließe ein beliebiges
    # „<befehl>?“ irgendwo im Text jede Nachricht durch (auch für abgeschaltete Befehle).
    near_miss_words = message_list[:1] if explicitCmd else message_list
    for m in near_miss_words:
        for t in range(len(trap_list)):
            if m.endswith("?") and m[:-1].lower() == trap_list[t]:
                return True
    return False


def command_is_enabled(key) -> bool:
    """True, wenn der Befehl in der aktuellen trap_list steht (Funktion eingeschaltet)."""
    key = str(key).lower()
    return any(str(t).lower() == key for t in trap_list)

def stringSafeCheck(s, fromID=0):
    """Disabled: mesh text is not passed to shell; enable_runShellCmd is off by default."""
    return True

API_THROTTLE_MAX_ENTRIES = 1000
MESSAGE_COUNT_MAX_NODES = 1000


def bound_count_table(table, max_entries=MESSAGE_COUNT_MAX_NODES):
    """Zähler je Node begrenzen: über max_entries bleibt die Hälfte mit den höchsten Zählern."""
    if len(table) > max_entries:
        keep = sorted(table.items(), key=lambda item: item[1], reverse=True)[:max_entries // 2]
        table.clear()
        table.update(keep)
    return table


def api_throttle(node_id, rxInterface=None, channel=None, apiName=""):
    """
    Throttle API requests from nodes to prevent abuse.
    Returns False if not throttled, or a string message if throttled.
    """
    global apiThrottleList

    current_time = time.time()
    node_id_str = str(node_id)

    if is_authenticated_admin(node_id_str):
        return False  # Do not throttle admin nodes (nur angemeldet: DM + PKI)
    
    # Find or create the apiThrottleList entry
    node_entry = next((entry for entry in apiThrottleList if entry['node_id'] == node_id_str), None)
    if node_entry:
        # Update interface and channel if provided
        if rxInterface is not None:
            node_entry['rxInterface'] = rxInterface
        if channel is not None:
            node_entry['channel'] = channel
        # Check if the timeframe has expired
        if (current_time - node_entry['lastSeen']) > autoBanTimeframe:
            node_entry['api_throttle_count'] = 1
            node_entry['lastSeen'] = current_time
        else:
            node_entry['api_throttle_count'] += 1
            node_entry['lastSeen'] = current_time
            if node_entry['api_throttle_count'] > apiThrottleValue:
                logger.warning(f"System: Node {node_id_str} throttled on API {apiName} count: {node_entry['api_throttle_count']}")
                if autoBanEnabled:
                    ban_hammer(node_id_str, reason="API Throttle Exceeded")
                return "🚦 Hessenbot ausgelastet — bitte später erneut."
    else:
        # node not found, create a new entry
        entry = {
            'node_id': node_id_str,
            'first_seen': current_time,
            'lastSeen': current_time,
            'api_throttle_count': 1,
            'rxInterface': rxInterface,
            'channel': channel
        }
        if len(apiThrottleList) >= API_THROTTLE_MAX_ENTRIES:
            # abgelaufene Einträge raus, notfalls die ältesten (Absendernummern sind frei wählbar)
            apiThrottleList[:] = [e for e in apiThrottleList if (current_time - e['lastSeen']) <= autoBanTimeframe]
            if len(apiThrottleList) >= API_THROTTLE_MAX_ENTRIES:
                apiThrottleList.sort(key=lambda e: e['lastSeen'])
                del apiThrottleList[:len(apiThrottleList) - API_THROTTLE_MAX_ENTRIES + 1]
        apiThrottleList.append(entry)
        node_entry = entry 

    logger.debug(f"System: API Throttle check for Node {node_id} on API {apiName} count: {node_entry['api_throttle_count']}")
    return False  # Not throttled

# Auto-Ban-Zähler je Node (str) -> {'first_seen', 'lastSeen', 'auto_ban_count'}
_autoBanCounters = {}
AUTOBAN_COUNTERS_MAX = 1000


def ban_hammer(node_id, rxInterface=None, channel=None, reason=""):
    """
    Auto-ban nodes that exceed the message threshold within the timeframe.
    Returns True if the node is (or becomes) banned, False otherwise.
    """
    global autoBanlist, seenNodes, bbs_ban_list

    current_time = time.time()
    node_id_str = str(node_id)

    # Bewusst nur die Nummer (ohne PKI-Anmeldung): sonst könnten gefälschte Pakete mit einer
    # Admin-Nummer den Admin aussperren. Gedrosselt wird eine unangemeldete Admin-Nummer trotzdem.
    if isNodeAdmin(node_id_str):
        return False  # Do not ban admin nodes

    # Check if the node is already banned
    if node_id_str in bbs_ban_list or node_id_str in autoBanlist:
        return True  # Node is already banned
    
    # if no reason provided, dont ban just run that last check
    if reason == "":
        return False

    # Zähler in eigener Struktur: Einträge ohne 'nodeID' gehören nicht in seenNodes
    node_entry = _autoBanCounters.get(node_id_str)
    if node_entry:
        # Check if the timeframe has expired
        if (current_time - node_entry['lastSeen']) > autoBanTimeframe:
            node_entry['auto_ban_count'] = 1
            node_entry['lastSeen'] = current_time
        else:
            node_entry['auto_ban_count'] += 1
            node_entry['lastSeen'] = current_time
    else:
        # node not found, create a new entry
        if len(_autoBanCounters) >= AUTOBAN_COUNTERS_MAX:
            for stale in [k for k, v in _autoBanCounters.items() if (current_time - v['lastSeen']) > autoBanTimeframe]:
                del _autoBanCounters[stale]
            while len(_autoBanCounters) >= AUTOBAN_COUNTERS_MAX:
                del _autoBanCounters[min(_autoBanCounters, key=lambda k: _autoBanCounters[k]['lastSeen'])]
        node_entry = {
            'first_seen': current_time,
            'lastSeen': current_time,
            'auto_ban_count': 3,  # start at 3 to trigger ban faster
        }
        _autoBanCounters[node_id_str] = node_entry

    # Check if the node has exceeded the ban threshold
    if node_entry['auto_ban_count'] < autoBanThreshold:
        logger.debug(f"System: Node {node_id_str} auto-ban count: {node_entry['auto_ban_count']}")
        return False  # No ban applied

    # If the node has exceeded the ban threshold within the time window
    logger.info(f"System: Node {node_id_str} exceeded auto-ban threshold with {node_entry['auto_ban_count']} messages")
    if autoBanEnabled:
        # nur mit eingeschalteter Auto-Sperre wird die Node tatsächlich ignoriert
        if node_id_str not in autoBanlist:
            autoBanlist.append(node_id_str)
            save_autoBanList()
        logger.warning(f"System: Auto-banned node {node_id_str} Reason: {reason}")
        if node_id_str not in bbs_ban_list:
            bbs_ban_list.append(node_id_str)
            save_bbsBanList()
        return True  # Node is now banned

    return False  # No ban applied


from modules.cmd_throttle import (
    check_command_throttle as _check_command_throttle,
    extract_command_token,
    get_rate_limit_snapshot as _get_rate_limit_snapshot,
    is_cmd_rate_limited as _is_cmd_rate_limited,
    reset_rate_limit,
    take_unknown_dm_hint,
)


def is_cmd_rate_limited(node_id) -> bool:
    return _is_cmd_rate_limited(node_id, is_admin=is_authenticated_admin)


def check_command_throttle(node_id, command_token=None):
    # Globales Antwortbudget erschöpft: Befehl still übergehen (kein Handler, keine Antwort).
    # Notruf-Schlüsselwörter bleiben davon ausgenommen.
    if (
        not is_authenticated_admin(node_id)
        and not is_emergency_command(command_token)
        and reply_budget_exhausted()
    ):
        _log_reply_budget_exhausted()
        return ""
    return _check_command_throttle(
        node_id, command_token=command_token, is_admin=is_authenticated_admin
    )


def get_rate_limit_snapshot() -> list:
    def _resolve(node_key: str):
        try:
            nid = int(node_key)
            short = get_name_from_number(nid, "short", 1)
            long_n = get_name_from_number(nid, "long", 1)
            return short or "", long_n or "", f"!{nid:08x}"
        except (TypeError, ValueError):
            return "", "", node_key

    return _get_rate_limit_snapshot(resolve_names=_resolve)


def bbs_ban_list_file_path():
    from modules.paths import path_in_repo

    return path_in_repo("data/bbs_ban_list.txt")


def save_bbsBanList():
    # save the bbs_ban_list to file (absolute path — unabhängig vom Arbeitsverzeichnis)

    path = bbs_ban_list_file_path()
    ensure_parent_dir(path)
    try:
        with open(path, "w", encoding="utf-8") as f:
            for node in bbs_ban_list:
                if node:
                    f.write(f"{node}\n")
        logger.debug(f"System: BBS ban list saved to {path}")
        return True
    except OSError as e:
        logger.error(
            f"System: Error saving BBS ban list to {path}: {e}. "
            "Prüfe Besitzer/Rechte (z. B. sudo chown -R <bot-user>:<bot-user> data/ oder etc/set-permissions.sh)."
        )
        return False
    except Exception as e:
        logger.error(f"System: Error saving BBS ban list to {path}: {e}")
        return False


def load_bbsBanList():
    global bbs_ban_list
    loaded_list = []
    path = bbs_ban_list_file_path()
    try:
        with open(path, encoding="utf-8") as f:
            loaded_list = [line.strip() for line in f if line.strip()]
        logger.debug(
            f"System: BBS ban list now has {len(loaded_list)} entries loaded from {path}"
        )
    except FileNotFoundError:
        config_val = config['bbs'].get('bbs_ban_list', '')
        if config_val:
            loaded_list = [x.strip() for x in config_val.split(',') if x.strip()]
        logger.debug("System: No BBS ban list file found, loaded from config or started empty")
    except Exception as e:
        logger.error(f"System: Error loading BBS ban list: {e}")

    # Merge loaded_list into bbs_ban_list, only adding new entries
    for node in loaded_list:
        if node not in bbs_ban_list:
            bbs_ban_list.append(node)

def _autoban_file_path():
    from modules.paths import path_in_repo
    return path_in_repo("data/autoban.json")

def save_autoBanList():
    global autoBanlist
    path = _autoban_file_path()
    ensure_parent_dir(path)
    try:
        import json
        with open(path, "w", encoding="utf-8") as f:
            json.dump(list(autoBanlist), f)
        logger.debug(f"System: autoBanlist saved ({len(autoBanlist)} entries)")
        return True
    except Exception as e:
        logger.error(f"System: Error saving autoBanlist: {e}")
        return False

def load_autoBanList():
    global autoBanlist
    path = _autoban_file_path()
    try:
        import json
        with open(path, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, list):
            for node in loaded:
                if node and node not in autoBanlist:
                    autoBanlist.append(node)
            logger.debug(f"System: autoBanlist loaded ({len(autoBanlist)} entries)")
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.error(f"System: Error loading autoBanlist: {e}")


def isNodeAdmin(nodeID):
    # check if the nodeID is in the bbs_admin_list
    if bbs_admin_list != ['']:
        for admin in bbs_admin_list:
            if str(nodeID) == admin:
                return True
    return False

# --- Admin-Anmeldung für Befehle aus dem Mesh -------------------------------------
# Absendernummern lassen sich fälschen. Der Empfangspfad (mesh_bot.onReceive) hinterlegt
# deshalb je Nachricht, von wem sie kam, ob sie eine DM an den Bot war und ob die
# Meshtastic-Bibliothek das Paket als PKI-verschlüsselt meldet. Admin-Aktionen fragen
# is_authenticated_admin() statt nur die Nummer zu vergleichen.
ADMIN_AUTH_REFUSED = "Admin-Befehl nur per verschlüsselter DM (PKI)."
_rx_ctx = threading.local()


def packet_is_pki_encrypted(packet) -> bool:
    """True nur, wenn das empfangene Paket als PKI-verschlüsselt gemeldet wird."""
    return isinstance(packet, dict) and packet.get('pkiEncrypted') is True


def set_rx_context(node_id=0, is_dm=False, pki=False, device_id=1, reply=False) -> None:
    """Vom Empfangspfad je Textnachricht gesetzt (gilt für den laufenden Thread).

    ``reply``: der Bot beantwortet diese Nachricht (DM oder Kanalbefehl); was er dabei
    sendet, zählt gegen maxReplyChunks und maxReplyPacketsPerMin.
    """
    _rx_ctx.data = {
        "node_id": node_id,
        "is_dm": bool(is_dm),
        "pki": pki is True,
        "device_id": device_id,
        "reply": bool(reply),
    }


def clear_rx_context() -> None:
    _rx_ctx.data = None


def get_rx_context() -> dict:
    return dict(getattr(_rx_ctx, "data", None) or {})


def is_authenticated_admin(node_id=None) -> bool:
    """True nur für eine Admin-Node aus bbs_admin_list, deren laufende Nachricht eine DM an
    den Bot ist und – mit [bbs] adminRequirePki = True – PKI-verschlüsselt ankam.

    Ohne Empfangskontext (Scheduler, Web, Tests ohne set_rx_context) immer False.
    """
    ctx = get_rx_context()
    if not ctx:
        return False
    if node_id is None:
        node_id = ctx.get("node_id")
    if not isNodeAdmin(node_id):
        return False
    if str(node_id) != str(ctx.get("node_id")):
        return False
    if not ctx.get("is_dm"):
        return False
    import modules.settings as st

    if getattr(st, "bbs_admin_require_pki", True) and not ctx.get("pki"):
        return False
    return True


def admin_auth_refusal(node_id) -> str:
    """Hinweistext, wenn eine Admin-Nummer ohne gültige Anmeldung einen Admin-Befehl schickt, sonst ''."""
    if isNodeAdmin(node_id) and not is_authenticated_admin(node_id):
        return ADMIN_AUTH_REFUSED
    return ""


def isNodeBanned(nodeID):
    # check if the nodeID is in the bbs_ban_list
    for banned in bbs_ban_list:
        if str(nodeID) == banned:
            return True
    return False

def handle_bbsban(message, message_from_id, isDM):
    global bbs_ban_list
    msg = ""
    if not isDM:
        return "🤖only available in a Direct Message📵"
    if not is_authenticated_admin(message_from_id):
        return admin_auth_refusal(message_from_id) or NO_ALERTS
    if "?" in message:
        return "Ban or unban a node from posting to the BBS. Example: bannode add 1234567890 or bannode remove 1234567890"

    parts = message.lower().split()
    if len(parts) < 2 or parts[0] != "bannode":
        return "Please specify add, remove, or list. Example: bannode add 1234567890"

    action = parts[1]

    if action == "list":
        load_bbsBanList()  # Always reload from file for latest list
        if bbs_ban_list:
            return "BBS Ban List:\n" + "\n".join(bbs_ban_list)
        else:
            return "The BBS ban list is currently empty."

    if len(parts) < 3:
        return "Please specify add or remove and a node number. Example: bannode add 1234567890"

    node_id = parts[2].strip()
    if not node_id.isdigit():
        return "Invalid node number. Please provide a numeric node ID."

    if action == "add":
        if node_id not in bbs_ban_list:
            bbs_ban_list.append(node_id)
            save_bbsBanList()
            logger.warning(f"System: {message_from_id} added {node_id} to the BBS ban list")
            msg = f"Node {node_id} added to the BBS ban list"
        else:
            msg = f"Node {node_id} is already in the BBS ban list"
    elif action == "remove":
        if node_id in bbs_ban_list:
            bbs_ban_list.remove(node_id)
            save_bbsBanList()
            logger.warning(f"System: {message_from_id} removed {node_id} from the BBS ban list")
            msg = f"Node {node_id} removed from the BBS ban list"
        else:
            msg = f"Node {node_id} is not in the BBS ban list"
    else:
        msg = "Invalid action. Please use 'add', 'remove', or 'list'."

    return msg

def buffer_test_limit() -> int:
    """Größte Puffertest-Nachricht in Byte: maxBuffer, höchstens die Funkgrenze."""
    try:
        limit = int(maxBuffer)
    except (TypeError, ValueError):
        limit = MESH_CHUNK_TARGET_BYTES
    return max(16, min(limit, MESH_PAYLOAD_MAX_BYTES))


def buffer_test_message(step, steps) -> str:
    """Puffertest-Teil ``step`` von ``steps``: wächst gleichmäßig bis zur Grenze, nie leer, nie darüber."""
    steps = max(1, int(steps))
    step = min(max(1, int(step)), steps)
    total = max(12, (buffer_test_limit() * step) // steps)
    head = f"🔂{total} "
    fill = max(1, total - _utf8_len(head))
    return head + ''.join(random.choice('01') for _ in range(fill))


def handleMultiPing(nodeID=0, deviceID=1):
    global multiPingList
    if len(multiPingList) > 1:
        mPlCpy = multiPingList.copy()
        for i in range(len(mPlCpy)):
            message_id_from = mPlCpy[i]['message_from_id']
            count = mPlCpy[i]['count']
            type = mPlCpy[i]['type']
            deviceID = mPlCpy[i]['deviceID']
            channel_number = mPlCpy[i]['channel_number']
            start_count = mPlCpy[i]['startCount']

            if count > 1:
                count -= 1
                # update count in the list
                for j in range(len(multiPingList)):
                    if multiPingList[j]['message_from_id'] == message_id_from:
                        multiPingList[j]['count'] = count

                # handle bufferTest: Teil k von start_count, die Zahl ist die Länge in Byte
                if type == '🎙TEST':
                    ping_text = buffer_test_message(start_count - count + 1, start_count)
                else:
                    ping_text = f"🔂{count} {type}"

                # send the DM
                send_message(ping_text, channel_number, message_id_from, deviceID, bypassChuncking=True)
                if count < 2:
                    # remove the item from the list
                    for j in range(len(multiPingList)):
                        if multiPingList[j]['message_from_id'] == message_id_from:
                            multiPingList.pop(j)
                            break

# Alert broadcasting initialization
last_alerts = {
    "overdue": {"time": 0, "message": ""},
    "fema": {"time": 0, "message": ""},
    "uk": {"time": 0, "message": ""},
    "de": {"time": 0, "message": ""},
    "wx": {"time": 0, "message": ""},
    "volcano": {"time": 0, "message": ""},
}
def should_send_alert(alert_type, new_message, min_interval=1):
    now = time.time()
    last = last_alerts[alert_type]
    # Only send if enough time has passed AND the message is different
    if (now - last["time"]) > min_interval and new_message != last["message"]:
        last_alerts[alert_type]["time"] = now
        last_alerts[alert_type]["message"] = new_message
        return True
    return False

def handleAlertBroadcast(deviceID=1):
    try:
        overdueAlerts = NO_ALERTS
        clock = datetime.now()

        # Overdue check-in alert
        if checklist_enabled:
            overdueAlerts = format_overdue_alert()
            if overdueAlerts:
                if should_send_alert("overdue", overdueAlerts, min_interval=300): # 5 minutes interval for overdue alerts
                    send_message(overdueAlerts, emergency_responder_alert_channel, 0, emergency_responder_alert_interface)

        if not enableDEalerts or not deAlertAutoBroadcast:
            return False

        # Only allow API call every alert_duration minutes at xx:00, xx:20, xx:40
        if not (clock.minute % alert_duration == 0 and clock.second <= 17):
            return False

        deAlerts = get_nina_alerts()
        alert_types = [("de", deAlerts, True)]

        for alert_type, alert_msg, enabled in alert_types:
            if enabled and alert_msg and NO_ALERTS not in alert_msg and ERROR_FETCHING_DATA not in alert_msg:
                if should_send_alert(alert_type, alert_msg):
                    logger.debug(f"System: Sending {alert_type} alert to emergency responder channel {emergency_responder_alert_channel}")
                    send_message(alert_msg, emergency_responder_alert_channel, 0, emergency_responder_alert_interface)
                    if eAlertBroadcastChannel:
                        for ch in eAlertBroadcastChannel:
                            ch = ch.strip()
                            if ch:
                                logger.debug(f"System: Sending {alert_type} alert to aux channel {ch}")
                                time.sleep(splitDelay)
                                send_message(alert_msg, int(ch), 0, emergency_responder_alert_interface)
                    if warn_enabled:
                        # Für den Vergleich mit DAB+: diese Onlinewarnungen sind über Funk raus
                        from modules import warn_bridge

                        warn_bridge.mark_online_broadcast()
    except Exception as e:
        logger.error(f"System: Error in handleAlertBroadcast: {e}")
    return False

def onDisconnect(interface) -> None:
    """meshtastic.connection.lost — queue watchdog reconnect (TCP/meshtasticd idle drops).

    Orderly shutdown (SIGINT via systemd / update.sh) closes interfaces in
    exit_handler, which also publishes connection.lost. That path must not
    warn or schedule reconnect; unexpected drops while running still do.
    """
    idx = mesh_interface_index(interface)
    if bot_shutting_down:
        logger.info(
            "System: Meshtastic connection closed during shutdown"
            + (f" (interface{idx})" if idx else "")
        )
        return
    logger.warning(
        f"System: Meshtastic connection lost"
        + (f" (interface{idx})" if idx else "")
        + ", scheduling reconnect..."
    )
    if idx is not None:
        mark_interface_for_retry(idx, "connection.lost")
    try:
        interface.close()
    except Exception as e:
        logger.debug(f"System: onDisconnect close: {e}")

# Telemetry Functions
localTelemetryData = {}
def initialize_telemetryData():
    global localTelemetryData
    localTelemetryData[0] = {f'interface{i}': 0 for i in range(1, 10)}
    localTelemetryData[0].update({f'lastAlert{i}': '' for i in range(1, 10)})
    for i in range(1, 10):
        localTelemetryData[i] = {'numPacketsTx': 0, 'numPacketsRx': 0, 'numOnlineNodes': 0, 'numPacketsTxErr': 0, 'numPacketsRxErr': 0, 'numTotalNodes': 0}

# indented to be called from the main loop
initialize_telemetryData()

def getNodeFirmware(nodeID=0, nodeInt=1):
    interface = globals()[f'interface{nodeInt}']
    # get the firmware version of the node
    # this is a workaround because .localNode.getMetadata spits out a lot of debug info which cant be suppressed
    # Create a StringIO object to capture the 
    output_capture = io.StringIO()
    with contextlib.redirect_stdout(output_capture), contextlib.redirect_stderr(output_capture):
        interface.localNode.getMetadata()
    console_output = output_capture.getvalue()
    if "firmware_version" in console_output:
        fwVer = console_output.split("firmware_version: ")[1].split("\n")[0]
        return fwVer
    return -1

def compileFavoriteList(getInterfaceIDs=True):
    # build a list of favorite nodes to add to the device
    fav_list = []

    if getInterfaceIDs:
        logger.debug(f"System:compileFavoriteList Collecting Nodes for use on roof client_base only")
        # get the node IDs for each interface
        for i in range(1, 10):
            if globals().get(f'interface{i}') and globals().get(f'interface{i}_enabled'):
                myNodeNum = globals().get(f'myNodeNum{i}', 0)
                if myNodeNum != 0:
                    object = {'nodeID': myNodeNum, 'deviceID': i}
                    fav_list.append(object)
                    logger.debug(f"System:compileFavoriteList Added NodeID {myNodeNum} favorite list")

    if not getInterfaceIDs:
        logger.debug(f"System:compileFavoriteList Compiling Favorite Node List for use on bot to save DM keys only")
        if (bbs_admin_list != [0] or favoriteNodeList != ['']) or bbs_link_whitelist != [0]:
            logger.debug(f"System: Collecting Favorite Nodes to add to device(s)")
            # loop through each interface and add the favorite nodes
            for i in range(1, 10):
                if globals().get(f'interface{i}') and globals().get(f'interface{i}_enabled'):
                    for fav in bbs_admin_list + favoriteNodeList + bbs_link_whitelist:
                        if fav != 0 and fav != '' and fav is not None:
                            object = {'nodeID': fav, 'deviceID': i}
                            # check object not already in the list
                            if object not in fav_list:
                                fav_list.append(object)
                                logger.debug(f"System:compileFavoriteList Favorite Node {fav}")
    return fav_list

def displayNodeTelemetry(nodeID=0, rxNode=0, userRequested=False, include_packets=True):
    interface = globals()[f'interface{rxNode}']
    myNodeNum = globals().get(f'myNodeNum{rxNode}')
    global localTelemetryData
  
    # throttle the telemetry requests to prevent spamming the device
    if 1 <= rxNode <= 9:
        if time.time() - localTelemetryData[0][f'interface{rxNode}'] < 600 and not userRequested:
            return -1
        localTelemetryData[0][f'interface{rxNode}'] = time.time()

    # some telemetry data is not available in python-meshtastic?
    # bring in values from the last telemetry dump for the node
    numPacketsTx = localTelemetryData[rxNode].get('numPacketsTx', 0)
    numPacketsRx = localTelemetryData[rxNode].get('numPacketsRx', 0)
    numPacketsTxErr = localTelemetryData[rxNode].get('numPacketsTxErr', 0)
    numPacketsRxErr = localTelemetryData[rxNode].get('numPacketsRxErr', 0)
    numTotalNodes = localTelemetryData[rxNode].get('numTotalNodes', 0)
    totalOnlineNodes = localTelemetryData[rxNode].get('numOnlineNodes', 0)
    numRXDupes = localTelemetryData[rxNode].get('numRXDupes', 0)
    numTxRelays = localTelemetryData[rxNode].get('numTxRelays', 0)
    heapFreeBytes = localTelemetryData[rxNode].get('heapFreeBytes', 0)
    heapTotalBytes = localTelemetryData[rxNode].get('heapTotalBytes', 0)
    # get the telemetry data for a node
    chutil = round(interface.nodes.get(decimal_to_hex(myNodeNum), {}).get("deviceMetrics", {}).get("channelUtilization", 0), 1)
    airUtilTx = round(interface.nodes.get(decimal_to_hex(myNodeNum), {}).get("deviceMetrics", {}).get("airUtilTx", 0), 1)
    uptimeSeconds = interface.nodes.get(decimal_to_hex(myNodeNum), {}).get("deviceMetrics", {}).get("uptimeSeconds", 0)
    batteryLevel = interface.nodes.get(decimal_to_hex(myNodeNum), {}).get("deviceMetrics", {}).get("batteryLevel", 0)
    voltage = interface.nodes.get(decimal_to_hex(myNodeNum), {}).get("deviceMetrics", {}).get("voltage", 0)
    #numPacketsRx = interface.nodes.get(decimal_to_hex(myNodeNum), {}).get("localStats", {}).get("numPacketsRx", 0)
    #numPacketsTx = interface.nodes.get(decimal_to_hex(myNodeNum), {}).get("localStats", {}).get("numPacketsTx", 0)
    numTotalNodes = len(interface.nodes) 
    
    dataResponse = f"Telemetry:{rxNode}"

    # packet counters stay in internal logs; mesh !sysinfo omits them
    if include_packets:
        dataResponse += (
            f" numPacketsRx:{numPacketsRx} numPacketsRxErr:{numPacketsRxErr}"
            f" numPacketsTx:{numPacketsTx} numPacketsTxErr:{numPacketsTxErr}"
        )

    # Channel utilization and airUtilTx
    dataResponse += " ChUtil%:" + str(round(chutil, 2)) + " AirTx%:" + str(round(airUtilTx, 2))

    if chutil > 40:
        logger.warning(f"System: High Channel Utilization {chutil}% on Device: {rxNode}")

    if airUtilTx > 25:
        logger.warning(f"System: High Air Utilization {airUtilTx}% on Device: {rxNode}")

    # Number of nodes
    dataResponse += " totalNodes:" + str(numTotalNodes) + " Online:" + str(totalOnlineNodes)

    # Uptime
    uptimeSeconds = getPrettyTime(uptimeSeconds)
    dataResponse += " Uptime:" + str(uptimeSeconds)

    # add battery info to the response
    emji = "🔌" if batteryLevel == 101 else "🪫" if batteryLevel < 10 else "🔋"
    dataResponse += f" Volt:{round(voltage, 1)}"

    if batteryLevel < 25:
        logger.warning(f"System: Low Battery Level: {batteryLevel}{emji} on Device: {rxNode}")
        send_message(f"Low Battery Level: {batteryLevel}{emji} on Device: {rxNode}", {secure_channel}, 0, {secure_interface})
    elif batteryLevel < 10:
        logger.critical(f"System: Critical Battery Level: {batteryLevel}{emji} on Device: {rxNode}")

    # if numRXDupes,numTxRelays,heapFreeBytes,heapTotalBytes are available loge them
    # if numRXDupes != 0:
    #     dataResponse += f" RXDupes:{numRXDupes}"
    #     logger.debug(f"System: Device {rxNode} RX Dupes:{numRXDupes}")
    # if numTxRelays != 0:
    #     dataResponse += f" TxRelays:{numTxRelays}"
    #     logger.debug(f"System: Device {rxNode} TX Relays:{numTxRelays}")
    # if heapFreeBytes != 0 and heapTotalBytes != 0:
    #     logger.debug(f"System: Device {rxNode} Heap Memory Free:{heapFreeBytes} Total:{heapTotalBytes}")
        #dataResponse += f" Heap:{heapFreeBytes}/{heapTotalBytes}"

    return dataResponse

positionMetadata = {}
# Last nodes.json snapshot: node_id -> {lat, lon, updated, shortName?} (degrees WGS84)
mesh_map_node_positions: dict[int, dict] = {}
meshLeaderboard = {}
def initializeMeshLeaderboard():
    global meshLeaderboard
    # Leaderboard for tracking extreme metrics
    meshLeaderboard = {
        'lowestBattery': {'nodeID': None, 'value': 101, 'timestamp': 0},  # 🪫
        'longestUptime': {'nodeID': None, 'value': 0, 'timestamp': 0},    # 🕰️
        'fastestSpeed': {'nodeID': None, 'value': 0, 'timestamp': 0},     # 🚓
        'fastestAirSpeed': {'nodeID': None, 'value': 0, 'timestamp': 0},  # ✈️
        'highestAltitude': {'nodeID': None, 'value': 0, 'timestamp': 0},  # 🚀
        'tallestNode': {'nodeID': None, 'value': 0, 'timestamp': 0},      # 🪜
        'coldestTemp': {'nodeID': None, 'value': 999, 'timestamp': 0},    # 🥶
        'hottestTemp': {'nodeID': None, 'value': -999, 'timestamp': 0},   # 🥵
        'worstAirQuality': {'nodeID': None, 'value': 0, 'timestamp': 0},  # 💨
        'mostTMessages': {'nodeID': None, 'value': 0, 'timestamp': 0},    # 💬
        'mostMessages': {'nodeID': None, 'value': 0, 'timestamp': 0},     # 💬
        'highestDBm': {'nodeID': None, 'value': -999, 'timestamp': 0},    # 📶
        'weakestDBm': {'nodeID': None, 'value': 999, 'timestamp': 0},     # 📶
        'mostReactions': {'nodeID': None, 'value': 0, 'timestamp': 0},    # ❤️
        'mostPaxWiFi': {'nodeID': None, 'value': 0, 'timestamp': 0},      # 👥
        'mostPaxBLE': {'nodeID': None, 'value': 0, 'timestamp': 0},       # 👥
        'adminPackets': [],      # 🚨
        'tunnelPackets': [],     # 🚨
        'audioPackets': [],      # ☎️
        'simulatorPackets': [],  # 🤖
        'emojiCounts': {},       # Track emoji counts per node
        'emojiTypeCounts': {},   # Track emoji type counts
        'nodeMessageCounts': {},  # Track total message counts per node
        'nodeTMessageCounts': {}  # Track total Tmessage counts per node
    }

initializeMeshLeaderboard()

# Known Meshtastic firmware PKI routing errors and practical operator guidance.
PKI_ROUTING_ERROR_HINTS = {
    'PKI_SEND_FAIL_PUBLIC_KEY': 'bot does not have destination public key. or key is missing from the device. Add the destination nodeID to the favorite nodes list, then retry.',
    'PKI_UNKNOWN_PUBKEY': 'Receiver could not decrypt PKI packet due to missing sender public key. Trigger a NodeInfo exchange both directions, then retry.',
    'PKI_FAILED': 'PKI was explicitly requested but send prerequisites were not met. Verify PKI-capable firmware/config, key material, and direct-send destination.',
}

# Protobuf enum „no error“ — ROUTING_APP-Acks, kein Bot-/Mesh-Fehler
_BENIGN_ROUTING_REASONS = frozenset({
    '', '0', 'NONE', 'NO_ERROR', 'ROUTING_ERROR_NONE', 'ROUTING_ERROR_NO_ERROR',
})


def _significant_routing_error(reason) -> bool:
    if reason is None:
        return False
    label = str(reason).strip().upper()
    if label in _BENIGN_ROUTING_REASONS:
        return False
    if label.endswith('_NONE') or label.endswith('.NONE'):
        return False
    return True

# Plausible range for EnvironmentMetrics.temperature (°C); filters wrong units / corrupt values.
_LEADERBOARD_TEMP_MIN_C = -90.0
_LEADERBOARD_TEMP_MAX_C = 70.0


def _ambient_temperature_plausible_celsius(temp: float) -> bool:
    return _LEADERBOARD_TEMP_MIN_C <= temp <= _LEADERBOARD_TEMP_MAX_C


_LEADERBOARD_MESH_MAP_CACHE_SEC = 90.0
_leaderboard_mesh_map_cache: tuple[float, dict | None] = (0.0, None)


def _local_mesh_bot_node_nums() -> set[int]:
    out: set[int] = set()
    for i in range(1, 10):
        if not globals().get(f"interface{i}_enabled"):
            continue
        n = globals().get(f"myNodeNum{i}")
        if n is None:
            continue
        try:
            out.add(int(n))
        except (TypeError, ValueError):
            pass
    return out


def fetch_leaderboard_mesh_map_nodes_cached() -> dict | None:
    """GET leaderboardMeshMapURL; returns dict nodeId(str)->metrics or None. Short-lived cache."""
    global _leaderboard_mesh_map_cache
    if not globals().get("leaderboard_mesh_map_enabled"):
        return None
    url = (globals().get("leaderboard_mesh_map_url") or "").strip()
    if not url:
        return None
    now_t = time.time()
    ts, cached = _leaderboard_mesh_map_cache
    if isinstance(cached, dict) and (now_t - ts) < _LEADERBOARD_MESH_MAP_CACHE_SEC:
        return cached

    timeout = globals().get("urlTimeoutSeconds", 15) or 15
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "HessenBot/leaderboard (mesh-map snapshot)"},
        )
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            raw = resp.read().decode()
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            _leaderboard_mesh_map_cache = (now_t, parsed)
            return parsed
    except Exception as e:
        logger.debug(f"System: leaderboard mesh map JSON fetch/parse failed: {e}")

    _leaderboard_mesh_map_cache = (now_t, None)
    return None


def _lat_lon_degrees_from_map_json(lat_raw, lon_raw) -> tuple[float | None, float | None]:
    """map.meshhessen nodes.json uses lat/lon as 1e7-scaled integers (Meshtastic convention)."""
    if lat_raw is None or lon_raw is None:
        return None, None
    try:
        lat = float(lat_raw)
        lon = float(lon_raw)
    except (TypeError, ValueError):
        return None, None
    if abs(lat) > 90:
        lat /= 1e7
    if abs(lon) > 180:
        lon /= 1e7
    if abs(lat) > 90 or abs(lon) > 180:
        return None, None
    return lat, lon


def merge_leaderboard_from_mesh_map_nodes(data: dict, now: float) -> None:
    """Merge flat Meshtastic map-style nodes dict (e.g. map.meshhessen.de nodes.json).

    Typical fields per node: batteryLevel, uptime, temperature, altitude; latitude/longitude
    update mesh_map_node_positions for !loc / get_node_location fallbacks.

    No SNR / groundSpeed on this feed; those stay from local RX / NodeDB.
    """
    global mesh_map_node_positions
    if not isinstance(data, dict):
        return
    my_nodes = _local_mesh_bot_node_nums()
    rx_fallback = 1

    new_positions: dict[int, dict] = {}

    for key, raw in data.items():
        if not isinstance(raw, dict):
            continue
        try:
            nid = int(str(key))
        except (TypeError, ValueError):
            continue
        if not nid:
            continue

        la, lo = _lat_lon_degrees_from_map_json(
            raw.get("latitude"),
            raw.get("longitude"),
        )
        if la is not None and lo is not None:
            snap: dict = {"lat": la, "lon": lo, "updated": now}
            sn = raw.get("shortName")
            if isinstance(sn, str) and sn.strip():
                snap["shortName"] = sn.strip()
            alt_snap = raw.get("altitude")
            if alt_snap is not None:
                try:
                    snap["altitude"] = float(alt_snap)
                except (TypeError, ValueError):
                    pass
            new_positions[nid] = snap

        bl = raw.get("batteryLevel")
        if bl is not None:
            try:
                battery = float(bl)
                if battery > 0 and battery < float(meshLeaderboard["lowestBattery"]["value"]):
                    meshLeaderboard["lowestBattery"] = {
                        "nodeID": nid,
                        "value": battery,
                        "timestamp": now,
                    }
            except (TypeError, ValueError):
                pass

        if nid not in my_nodes:
            uptime_val = raw.get("uptime")
            if uptime_val is not None:
                try:
                    uptime = float(uptime_val)
                    if uptime > float(meshLeaderboard["longestUptime"]["value"]):
                        meshLeaderboard["longestUptime"] = {
                            "nodeID": nid,
                            "value": uptime,
                            "timestamp": now,
                        }
                except (TypeError, ValueError):
                    pass

        temp_val = raw.get("temperature")
        if temp_val is not None:
            try:
                apply_environment_temperature_to_leaderboard(
                    nid, float(temp_val), rx_node=rx_fallback
                )
            except (TypeError, ValueError):
                pass

        alt = raw.get("altitude")
        if alt is not None:
            try:
                pos = {"altitude": float(alt)}
                apply_leaderboard_altitude_speed_from_position(nid, pos, now)
            except (TypeError, ValueError):
                pass

    mesh_map_node_positions = new_positions


def apply_environment_temperature_to_leaderboard(
    node_id: int, temp: float, rx_node: int = 1
) -> None:
    """Update coldest/hottest records from one environment temperature reading (°C)."""
    global meshLeaderboard
    if not node_id:
        return
    try:
        temp = float(temp)
    except (TypeError, ValueError):
        return
    if not _ambient_temperature_plausible_celsius(temp):
        return
    current_time = time.time()
    try:
        if temp < float(meshLeaderboard['coldestTemp']['value']):
            meshLeaderboard['coldestTemp'] = {
                'nodeID': node_id,
                'value': temp,
                'timestamp': current_time,
            }
            if logMetaStats:
                logger.info(
                    f"System: 🥶 New coldest temp record: {temp}°C from NodeID:{node_id} "
                    f"ShortName:{get_name_from_number(node_id, 'short', rx_node)}"
                )
        if temp > float(meshLeaderboard['hottestTemp']['value']):
            meshLeaderboard['hottestTemp'] = {
                'nodeID': node_id,
                'value': temp,
                'timestamp': current_time,
            }
            if logMetaStats:
                logger.info(
                    f"System: 🥵 New hottest temp record: {temp}°C from NodeID:{node_id} "
                    f"ShortName:{get_name_from_number(node_id, 'short', rx_node)}"
                )
    except Exception as e:
        logger.debug(f"System: leaderboard temperature update error: {e}")


def apply_leaderboard_altitude_speed_from_position(
    node_id: int, position_data: dict, timestamp: float
) -> None:
    """Update tallest / highest altitude / ground & airspeed from a position dict (NodeDB or packet)."""
    global meshLeaderboard
    if not node_id or not isinstance(position_data, dict):
        return
    try:
        if position_data.get("altitude") is None:
            return
        altitude = position_data["altitude"]
        highflying = altitude > highfly_altitude

        if altitude < (highfly_altitude - 100):
            if altitude > meshLeaderboard["tallestNode"]["value"]:
                meshLeaderboard["tallestNode"] = {
                    "nodeID": node_id,
                    "value": altitude,
                    "timestamp": timestamp,
                }
        if highflying:
            if altitude > meshLeaderboard["highestAltitude"]["value"]:
                meshLeaderboard["highestAltitude"] = {
                    "nodeID": node_id,
                    "value": altitude,
                    "timestamp": timestamp,
                }
        if position_data.get("groundSpeed") is not None:
            speed = position_data["groundSpeed"]
            if not highflying and speed > meshLeaderboard["fastestSpeed"]["value"]:
                meshLeaderboard["fastestSpeed"] = {
                    "nodeID": node_id,
                    "value": speed,
                    "timestamp": timestamp,
                }
            elif highflying and speed > meshLeaderboard["fastestAirSpeed"]["value"]:
                meshLeaderboard["fastestAirSpeed"] = {
                    "nodeID": node_id,
                    "value": speed,
                    "timestamp": timestamp,
                }
    except Exception as e:
        logger.debug(f"System: leaderboard position metrics error: {e}")


def apply_environment_iaq_to_leaderboard(
    node_id: int, iaq: float, rx_node: int = 1
) -> None:
    global meshLeaderboard
    if not node_id:
        return
    try:
        iaq = float(iaq)
        if iaq > float(meshLeaderboard["worstAirQuality"]["value"]):
            meshLeaderboard["worstAirQuality"] = {
                "nodeID": node_id,
                "value": iaq,
                "timestamp": time.time(),
            }
            if logMetaStats:
                logger.info(
                    f"System: 💨 New worst air quality record: IAQ {iaq} from NodeID:{node_id} "
                    f"ShortName:{get_name_from_number(node_id, 'short', rx_node)}"
                )
    except (TypeError, ValueError):
        return


def sync_leaderboard_from_nodedb() -> None:
    """Merge NodeDB snapshot into meshLeaderboard (telemetry + last SNR + position).

    Meshtastic merges incoming packets into per-node dicts; this matches the map/explorer
    view and refreshes records that would otherwise stay stuck in leaderboard.pkl.

    Optionally merges a regional map snapshot (leaderboardMeshMapURL), e.g. mesh map JSON,
    into the same scoreboard (temperature, altitude, uptime, battery) without replacing
    local SNR/spikes from your own radios.

    Message-count leaderboards stay packet-driven only (no NodeDB / map snapshot source).
    """
    now = time.time()
    for i in range(1, 10):
        if not globals().get(f"interface{i}_enabled"):
            continue
        iface = globals().get(f"interface{i}")
        if iface is None:
            continue
        myn = globals().get(f"myNodeNum{i}", 777)
        nodes_by_num = getattr(iface, "nodesByNum", None)
        if nodes_by_num:
            node_iter = list(nodes_by_num.values())
        else:
            raw = getattr(iface, "nodes", None) or {}
            node_iter = list(raw.values()) if isinstance(raw, dict) else []

        for node in node_iter:
            if not isinstance(node, dict):
                continue
            num = node.get("num")
            if num is None:
                continue
            try:
                nid = int(num)
            except (TypeError, ValueError):
                continue
            if not nid:
                continue

            # Last heard SNR (same field as Sitrep / admin NodeDB table)
            if nid != myn:
                snr = node.get("snr")
                if snr is not None:
                    try:
                        dbm = float(snr)
                        if dbm > meshLeaderboard["highestDBm"]["value"]:
                            meshLeaderboard["highestDBm"] = {
                                "nodeID": nid,
                                "value": dbm,
                                "timestamp": now,
                            }
                        if dbm < meshLeaderboard["weakestDBm"]["value"]:
                            meshLeaderboard["weakestDBm"] = {
                                "nodeID": nid,
                                "value": dbm,
                                "timestamp": now,
                            }
                    except (TypeError, ValueError):
                        pass

            dm = node.get("deviceMetrics") or node.get("device_metrics")
            if isinstance(dm, dict):
                bl = dm.get("batteryLevel") if dm.get("batteryLevel") is not None else dm.get("battery_level")
                if bl is not None:
                    try:
                        battery = float(bl)
                        if battery > 0 and battery < float(meshLeaderboard["lowestBattery"]["value"]):
                            meshLeaderboard["lowestBattery"] = {
                                "nodeID": nid,
                                "value": battery,
                                "timestamp": now,
                            }
                    except (TypeError, ValueError):
                        pass
                if nid != myn:
                    up = (
                        dm.get("uptimeSeconds")
                        if dm.get("uptimeSeconds") is not None
                        else dm.get("uptime_seconds")
                    )
                    if up is not None:
                        try:
                            uptime = float(up)
                            if uptime > float(meshLeaderboard["longestUptime"]["value"]):
                                meshLeaderboard["longestUptime"] = {
                                    "nodeID": nid,
                                    "value": uptime,
                                    "timestamp": now,
                                }
                        except (TypeError, ValueError):
                            pass

            env = node.get("environmentMetrics") or node.get("environment_metrics")
            if isinstance(env, dict):
                t = env.get("temperature")
                if t is not None:
                    try:
                        apply_environment_temperature_to_leaderboard(nid, float(t), rx_node=i)
                    except (TypeError, ValueError):
                        pass
                iq = env.get("iaq")
                if iq is not None:
                    try:
                        apply_environment_iaq_to_leaderboard(nid, float(iq), rx_node=i)
                    except (TypeError, ValueError):
                        pass

            pos = node.get("position")
            if isinstance(pos, dict):
                apply_leaderboard_altitude_speed_from_position(nid, pos, now)

    remote = fetch_leaderboard_mesh_map_nodes_cached()
    if isinstance(remote, dict):
        merge_leaderboard_from_mesh_map_nodes(remote, now)


def compute_24h_nodedb_leaders(cutoff_ts: float | None = None) -> dict:
    """Fresh 24h leaderboard records from the current NodeDB.

    meshLeaderboard holds all-time records whose timestamp only refreshes when a
    value is beaten, so they age out of a 24h window and disappear from the
    dashboard. This scans nodes heard within the window and returns the current
    leaders (battery, uptime, SNR, altitude, speed, temperature) with a fresh
    timestamp, so the web dashboard always has populated, up-to-date data.
    Message-count leaders stay log/packet-driven and are not handled here.
    """
    if cutoff_ts is None:
        cutoff_ts = time.time() - 86400
    now = time.time()
    out: dict = {}

    def _better(key, nid, value, *, lower=False):
        cur = out.get(key)
        if cur is None or (value < cur["value"] if lower else value > cur["value"]):
            out[key] = {"nodeID": nid, "value": value, "timestamp": now}

    for i in range(1, 10):
        if not globals().get(f"interface{i}_enabled"):
            continue
        iface = globals().get(f"interface{i}")
        if iface is None:
            continue
        myn = globals().get(f"myNodeNum{i}", 777)
        nodes_by_num = getattr(iface, "nodesByNum", None)
        if nodes_by_num:
            node_iter = list(nodes_by_num.values())
        else:
            raw = getattr(iface, "nodes", None) or {}
            node_iter = list(raw.values()) if isinstance(raw, dict) else []

        for node in node_iter:
            if not isinstance(node, dict):
                continue
            try:
                nid = int(node.get("num"))
            except (TypeError, ValueError):
                continue
            if not nid:
                continue
            try:
                if float(node.get("lastHeard") or 0) < cutoff_ts:
                    continue
            except (TypeError, ValueError):
                continue

            if nid != myn:
                snr = node.get("snr")
                if snr is not None:
                    try:
                        dbm = float(snr)
                        _better("highestDBm", nid, dbm)
                        _better("weakestDBm", nid, dbm, lower=True)
                    except (TypeError, ValueError):
                        pass

            dm = node.get("deviceMetrics") or node.get("device_metrics")
            if isinstance(dm, dict):
                bl = dm.get("batteryLevel")
                if bl is None:
                    bl = dm.get("battery_level")
                if bl is not None:
                    try:
                        battery = float(bl)
                        if 0 < battery <= 100:
                            _better("lowestBattery", nid, battery, lower=True)
                    except (TypeError, ValueError):
                        pass
                if nid != myn:
                    up = dm.get("uptimeSeconds")
                    if up is None:
                        up = dm.get("uptime_seconds")
                    if up is not None:
                        try:
                            _better("longestUptime", nid, float(up))
                        except (TypeError, ValueError):
                            pass

            env = node.get("environmentMetrics") or node.get("environment_metrics")
            if isinstance(env, dict):
                t = env.get("temperature")
                if t is not None:
                    try:
                        tv = float(t)
                        _better("coldestTemp", nid, tv, lower=True)
                        _better("hottestTemp", nid, tv)
                    except (TypeError, ValueError):
                        pass

            pos = node.get("position")
            if isinstance(pos, dict):
                alt = pos.get("altitude")
                if alt is not None:
                    try:
                        _better("highestAltitude", nid, float(alt))
                    except (TypeError, ValueError):
                        pass
                gs = pos.get("groundSpeed")
                if gs is not None:
                    try:
                        sv = float(gs)
                        if sv > 0:
                            _better("fastestSpeed", nid, sv)
                    except (TypeError, ValueError):
                        pass
    return out


def consumeMetadata(packet, rxNode=0, channel=-1):
    global positionMetadata, localTelemetryData, meshLeaderboard
    uptime = battery = temp = iaq = nodeID = 0
    deviceMetrics, envMetrics, localStats = {}, {}, {}

    from modules.mesh_sim_tunnel import unwrap_sim_tunnel_packet

    unwrapped, inner_port = unwrap_sim_tunnel_packet(packet)
    if unwrapped:
        meshLeaderboard["simTunnelUnwrapCount"] = (
            meshLeaderboard.get("simTunnelUnwrapCount", 0) + 1
        )

    # update telemetry data for the device
    try:
        packet_type = ''
        if packet.get('decoded'):
            packet_type = packet['decoded']['portnum']
            nodeID = packet['from']
        
        # if not a bot ID track it
        if nodeID != globals().get(f'myNodeNum{rxNode}') and nodeID != 0:
            # consider Meta for highest and weakest DBm
            if packet.get('rxSnr') is not None:
                dbm = packet['rxSnr']
                if dbm > meshLeaderboard['highestDBm']['value']:
                    meshLeaderboard['highestDBm'] = {'nodeID': nodeID, 'value': dbm, 'timestamp': time.time()}
                if dbm < meshLeaderboard['weakestDBm']['value']:
                    meshLeaderboard['weakestDBm'] = {'nodeID': nodeID, 'value': dbm, 'timestamp': time.time()}

            # Meta for most Messages leaderboard
            if packet_type == 'TEXT_MESSAGE':
                # if packet isnt TO a my_node_id count it
                if packet.get('to') not in my_node_ids:
                    message_count = meshLeaderboard.get('nodeMessageCounts', {})
                    message_count[nodeID] = message_count.get(nodeID, 0) + 1
                    bound_count_table(message_count)
                    meshLeaderboard['nodeMessageCounts'] = message_count
                    if message_count[nodeID] > meshLeaderboard['mostMessages']['value']:
                        meshLeaderboard['mostMessages'] = {'nodeID': nodeID, 'value': message_count[nodeID], 'timestamp': time.time()}
            elif packet_type == 'TELEMETRY_APP':
                tmessage_count = meshLeaderboard.get('nodeTMessageCounts', {})
                tmessage_count[nodeID] = tmessage_count.get(nodeID, 0) + 1
                bound_count_table(tmessage_count)
                meshLeaderboard['nodeTMessageCounts'] = tmessage_count
                if tmessage_count[nodeID] > meshLeaderboard['mostTMessages']['value']:
                    meshLeaderboard['mostTMessages'] = {'nodeID': nodeID, 'value': tmessage_count[nodeID], 'timestamp': time.time()}
        
    except Exception as e:
        logger.debug(f"System: Metadata decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # TELEMETRY packets
    if packet_type == 'TELEMETRY_APP':
        if debugMetadata and 'TELEMETRY_APP' not in metadataFilter:
            print(f"DEBUG TELEMETRY_APP: {packet}\n\n")
        telemetry_packet = packet['decoded']['telemetry']
        # Track device metrics (battery, uptime)
        dm_raw = telemetry_packet.get("deviceMetrics") or telemetry_packet.get(
            "device_metrics"
        )
        if dm_raw and isinstance(dm_raw, dict):
            deviceMetrics = dm_raw
            current_time = time.time()
            # Track lowest battery 🪫
            try:
                bl_raw = deviceMetrics.get("batteryLevel")
                if bl_raw is None:
                    bl_raw = deviceMetrics.get("battery_level")
                if bl_raw is not None:
                    battery = float(bl_raw)
                    if battery > 0 and battery < float(meshLeaderboard['lowestBattery']['value']):
                        meshLeaderboard['lowestBattery'] = {'nodeID': nodeID, 'value': battery, 'timestamp': current_time}
                        if logMetaStats:
                            logger.info(f"System: 🪫 New low battery record: {battery}% from NodeID:{nodeID} ShortName:{get_name_from_number(nodeID, 'short', rxNode)}")
            except Exception as e:
                logger.debug(f"System: TELEMETRY_APP batteryLevel error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

            # Track longest uptime 🕰️
            try:
                # if not a bot ID track it
                if nodeID != globals().get(f'myNodeNum{rxNode}') and nodeID != 0:
                    up_raw = deviceMetrics.get("uptimeSeconds")
                    if up_raw is None:
                        up_raw = deviceMetrics.get("uptime_seconds")
                    if up_raw is not None:
                        uptime = float(up_raw)
                        longest_uptime = float(meshLeaderboard['longestUptime']['value'])
                        if uptime > longest_uptime:
                            meshLeaderboard['longestUptime'] = {'nodeID': nodeID, 'value': uptime, 'timestamp': current_time}
            except Exception as e:
                logger.debug(f"System: TELEMETRY_APP uptimeSeconds error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

        # Track environment metrics (temperature, air quality)
        envMetrics = telemetry_packet.get('environmentMetrics') or telemetry_packet.get(
            'environment_metrics'
        )
        if envMetrics and isinstance(envMetrics, dict):
            current_time = time.time()
            try:
                if envMetrics.get('temperature') is not None and nodeID:
                    temp = float(envMetrics['temperature'])
                    apply_environment_temperature_to_leaderboard(
                        int(nodeID), temp, rx_node=rxNode
                    )
            except Exception as e:
                logger.debug(
                    f"System: TELEMETRY_APP temperature error: Device: {rxNode} Channel: {channel} {e} packet {packet}"
                )

            try:
                if envMetrics.get("iaq") is not None and nodeID:
                    apply_environment_iaq_to_leaderboard(
                        int(nodeID), float(envMetrics["iaq"]), rx_node=rxNode
                    )
            except Exception as e:
                logger.debug(
                    f"System: TELEMETRY_APP iaq error: Device: {rxNode} Channel: {channel} {e} packet {packet}"
                )

        # Update localStats in telemetryData (own node only — Remote LocalStats is another radio).
        local_stats_raw = telemetry_packet.get("localStats") or telemetry_packet.get(
            "local_stats"
        )
        if local_stats_raw and isinstance(local_stats_raw, dict):
            my_num = globals().get(f"myNodeNum{rxNode}")
            is_local = False
            try:
                is_local = my_num is not None and int(nodeID) == int(my_num)
            except (TypeError, ValueError):
                is_local = False
            if is_local:
                try:
                    # Keep zeros too (counters can be 0 right after reboot).
                    localTelemetryData[rxNode].update(local_stats_raw)
                except Exception as e:
                    logger.debug(
                        f"System: TELEMETRY_APP localStats error: Device: {rxNode} "
                        f"Channel: {channel} {e} packet {packet}"
                    )
                try:
                    from modules.link_status import observe_local_stats

                    observe_local_stats(rxNode, local_stats_raw)
                except Exception as e:
                    logger.debug(f"System: link_status localStats observe failed: {e}")

    #POSITION_APP packets
    if packet_type == 'POSITION_APP':
        try:
            if debugMetadata and 'POSITION_APP' not in metadataFilter:
                print(f"DEBUG POSITION_APP: {packet}\n\n")
            position_stats_keys = ['altitude', 'groundSpeed', 'precisionBits']
            position_data = packet['decoded']['position']
            if nodeID not in positionMetadata:
                positionMetadata[nodeID] = {}
            # Capture prior altitude before overwrite — used to filter GPS spikes for highfly.
            _prev_hf_alt = positionMetadata[nodeID].get('altitude')
            for key in position_stats_keys:
                positionMetadata[nodeID][key] = position_data.get(key, 0)
 
            lb_ts = time.time()
            if position_data.get("altitude") is not None:
                apply_leaderboard_altitude_speed_from_position(
                    nodeID, position_data, lb_ts
                )
            try:
                from modules.location_request import try_complete_pending_location

                try_complete_pending_location(
                    nodeID,
                    lat=position_data.get("latitude"),
                    lon=position_data.get("longitude"),
                )
            except Exception as _loc_e:
                logger.debug(f"System: location_request complete hook: {_loc_e}")
            if position_data.get("altitude") is not None:
                altitude = position_data["altitude"]
                highflying = altitude > highfly_altitude
                if logMetaStats:

                    def _lb_just_updated(key: str) -> bool:
                        r = meshLeaderboard[key]
                        return r.get("nodeID") == nodeID and abs(
                            float(r.get("timestamp", 0)) - lb_ts
                        ) < 0.05

                    if altitude < (highfly_altitude - 100) and _lb_just_updated(
                        "tallestNode"
                    ):
                        logger.info(
                            f"System: 🪜 New tallest node record: {altitude}m from NodeID:{nodeID} "
                            f"ShortName:{get_name_from_number(nodeID, 'short', rxNode)}"
                        )
                    if highflying and _lb_just_updated("highestAltitude"):
                        logger.info(
                            f"System: 🚀 New altitude record: {altitude}m from NodeID:{nodeID} "
                            f"ShortName:{get_name_from_number(nodeID, 'short', rxNode)}"
                        )
                    sp = position_data.get("groundSpeed")
                    if sp is not None:
                        if not highflying and _lb_just_updated("fastestSpeed"):
                            logger.info(
                                f"System: 🚓 New speed record: {sp} km/h from NodeID:{nodeID} "
                                f"ShortName:{get_name_from_number(nodeID, 'short', rxNode)}"
                            )
                        elif highflying and _lb_just_updated("fastestAirSpeed"):
                            logger.info(
                                f"System: ✈️ New air speed record: {sp} km/h from NodeID:{nodeID} "
                                f"ShortName:{get_name_from_number(nodeID, 'short', rxNode)}"
                            )
            # if altitude is over highfly_altitude send a log and message for high-flying nodes and not in highfly_ignoreList
            if position_data.get('altitude', 0) > highfly_altitude and highfly_enabled and str(nodeID) not in highfly_ignoreList and not isNodeBanned(nodeID):
                hf_alt_now = position_data.get('altitude', 0)
                hf_lat = position_data.get('latitude')
                hf_lon = position_data.get('longitude')
                # Skip absurd GPS altitudes and single-packet spikes from near-ground.
                _hf_skip = False
                try:
                    if float(hf_alt_now) > 25000:
                        logger.debug(
                            f"System: Highfly skip absurd altitude {hf_alt_now}m NodeID:{nodeID}"
                        )
                        _hf_skip = True
                    elif (
                        _prev_hf_alt is not None
                        and float(_prev_hf_alt) < (highfly_altitude - 200)
                        and (float(hf_alt_now) - float(_prev_hf_alt)) > 2000
                    ):
                        logger.debug(
                            f"System: Highfly skip altitude spike "
                            f"{_prev_hf_alt}m→{hf_alt_now}m NodeID:{nodeID}"
                        )
                        _hf_skip = True
                except (TypeError, ValueError):
                    pass
                if not _hf_skip and (hf_lat is None or hf_lon is None):
                    logger.debug(f"System: Highfly skip missing lat/lon NodeID:{nodeID}")
                    _hf_skip = True

                last_alert_time = positionMetadata[nodeID].get('lastHighFlyAlert', 0)
                current_time = time.time()
                # Throttle same-node alerts (30 min); do not return early — still update packetCount.
                if not _hf_skip and current_time - last_alert_time < 1800:
                    _hf_skip = True
                # Limit über alle Nodes: gefälschte Absender umgehen die Sperrzeit je Node
                if not _hf_skip and not auto_alert_allowed("highfly", current_time):
                    logger.debug(f"System: Highfly alert limit reached, skip NodeID:{nodeID}")
                    _hf_skip = True

                if not _hf_skip:
                    logger.info(
                        f"System: High Altitude {hf_alt_now}m on Device: {rxNode} "
                        f"Channel: {channel} NodeID:{nodeID} Lat:{hf_lat} Lon:{hf_lon}"
                    )
                    positionMetadata[nodeID]['lastHighFlyAlert'] = current_time
                    prefer_icao = positionMetadata[nodeID].get('lastHighFlyIcao24')
                    short_n = clean_node_name(get_name_from_number(nodeID, 'short', rxNode))
                    hex_n = decimal_to_hex(nodeID)

                    # OpenSky lookup is a blocking HTTP call; run on a background thread.
                    def _highfly_alert(
                        lat=hf_lat,
                        lon=hf_lon,
                        alt=hf_alt_now,
                        short_name=short_n,
                        hex_id=hex_n,
                        prefer=prefer_icao,
                        meta_node=nodeID,
                    ):
                        try:
                            from modules.locationdata import (
                                enrich_highfly_flight_info,
                                format_highfly_alert,
                                get_openskynetwork,
                            )

                            flight_info = None
                            if (
                                highfly_check_openskynetwork
                                and lat is not None
                                and lon is not None
                                and alt is not None
                            ):
                                flight_info = get_openskynetwork(
                                    lat, lon, node_altitude=alt, prefer_icao24=prefer
                                )
                                if flight_info and isinstance(flight_info, dict):
                                    icao = (flight_info.get("icao24") or "").strip().lower()
                                    if icao and icao != "n/a":
                                        try:
                                            positionMetadata[meta_node]['lastHighFlyIcao24'] = icao
                                        except Exception:
                                            pass
                                    # adsbdb typical route for alert text only (not stored).
                                    flight_info = enrich_highfly_flight_info(flight_info)
                            out_msg = format_highfly_alert(
                                short_name,
                                hex_id,
                                alt,
                                flight_info if isinstance(flight_info, dict) else None,
                            )
                            send_message(out_msg, highfly_channel, 0, highfly_interface)
                        except Exception as e:
                            logger.debug(f"System: Highfly: error: {e}")

                    threading.Thread(target=_highfly_alert, daemon=True).start()
            # Keep the positionMetadata dictionary at a maximum size
            if len(positionMetadata) > MAX_SEEN_NODES:
                # Remove the oldest entry
                oldest_nodeID = next(iter(positionMetadata))
                del positionMetadata[oldest_nodeID]
            # add a packet count to the positionMetadata for the node
            if 'packetCount' in positionMetadata[nodeID]:
                positionMetadata[nodeID]['packetCount'] += 1
            else:
                positionMetadata[nodeID]['packetCount'] = 1
        except Exception as e:
            logger.debug(f"System: POSITION_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # WAYPOINT_APP packets
    if packet_type == 'WAYPOINT_APP':
        try:
            if debugMetadata and 'WAYPOINT_APP' not in metadataFilter:
                print(f"DEBUG WAYPOINT_APP: {packet}\n\n")
            waypoint_data = packet['decoded']['waypoint']
            id = waypoint_data.get('id', 0)
            latitudeI = waypoint_data.get('latitudeI', 0)
            longitudeI = waypoint_data.get('longitudeI', 0)
            expire = waypoint_data.get('expire', 0)
            if expire == 1:
                expire = "Now"
            elif expire == 0:
                expire = "Never"
            else:
                expire = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(expire))
            description = waypoint_data.get('description', '')
            name = waypoint_data.get('name', '')
            if logMetaStats:
                logger.info(f"System: Waypoint from Device: {rxNode} Channel: {channel} NodeID:{nodeID} ID:{id} Lat:{latitudeI/1e7} Lon:{longitudeI/1e7} Expire:{expire} Name:{name} Desc:{description}")
        except Exception as e:
            logger.debug(f"System: WAYPOINT_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # NEIGHBORINFO_APP
    if packet_type == 'NEIGHBORINFO_APP':
        try:
            if debugMetadata and 'NEIGHBORINFO_APP' not in metadataFilter:
                print(f"DEBUG NEIGHBORINFO_APP: {packet}\n\n")
            neighbor_data = packet['decoded']
            neighbor_list = neighbor_data.get('neighbors', [])
            if logMetaStats:
                logger.info(f"System: Neighbor Info from Device: {rxNode} Channel: {channel} NodeID:{nodeID} Neighbors:{len(neighbor_list)}")
        except Exception as e:
            logger.debug(f"System: NEIGHBORINFO_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # TRACEROUTE_APP
    if packet_type == 'TRACEROUTE_APP':
        try:
            if debugMetadata and 'TRACEROUTE_APP' not in metadataFilter:
                print(f"DEBUG TRACEROUTE_APP: {packet}\n\n")
            traceroute_data = packet['decoded']
            # (add any logic here if needed)
        except Exception as e:
            logger.debug(f"System: TRACEROUTE_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # DETECTION_SENSOR_APP
    if packet_type == 'DETECTION_SENSOR_APP':
        try:
            if debugMetadata and 'DETECTION_SENSOR_APP' not in metadataFilter:
                print(f"DEBUG DETECTION_SENSOR_APP: {packet}\n\n")
            detection_data = packet['decoded']
            detction_text = detection_data.get('text', '')
            if detction_text != '':
                if logMetaStats:
                    logger.info(f"System: Detection Sensor Data from Device: {rxNode} Channel: {channel} NodeID:{nodeID} Text:{detction_text}")
                if detctionSensorAlert:
                    send_message(f"🚨Detection Sensor from Device: {rxNode} Channel: {channel} NodeID:{clean_node_name(get_name_from_number(nodeID,'long',rxNode))} Alert:{detction_text}", secure_channel, 0, secure_interface)
        except Exception as e:
            logger.debug(f"System: DETECTION_SENSOR_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # PAXCOUNTER_APP
    if packet_type == 'PAXCOUNTER_APP':
        try:
            if debugMetadata and 'PAXCOUNTER_APP' not in metadataFilter:
                print(f"DEBUG PAXCOUNTER_APP: {packet}\n\n")
            paxcounter_data = packet['decoded']['paxcounter']
            wifi_count = paxcounter_data.get('wifi', 0)
            ble_count = paxcounter_data.get('ble', 0)
            uptime = paxcounter_data.get('uptime', 0)
            current_time = time.time()
            # Track most WiFi
            if wifi_count > meshLeaderboard['mostPaxWiFi']['value']:
                meshLeaderboard['mostPaxWiFi'] = {'nodeID': nodeID, 'value': wifi_count, 'timestamp': current_time}
            # Track most BLE
            if ble_count > meshLeaderboard['mostPaxBLE']['value']:
                meshLeaderboard['mostPaxBLE'] = {'nodeID': nodeID, 'value': ble_count, 'timestamp': current_time}
            if logMetaStats:
                logger.info(f"System: Paxcounter Data from Device: {rxNode} Channel: {channel} NodeID:{nodeID} WiFi:{wifi_count} BLE:{ble_count} Uptime:{getPrettyTime(uptime)}")
        except Exception as e:
            logger.debug(f"System: PAXCOUNTER_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")
    
    # REMOTE_HARDWARE_APP
    if packet_type == 'REMOTE_HARDWARE_APP':
        try:
            if debugMetadata and 'REMOTE_HARDWARE_APP' not in metadataFilter:
                print(f"DEBUG REMOTE_HARDWARE_APP: {packet}\n\n")
            remote_hardware_data = packet['decoded']
            hardware_info = remote_hardware_data.get('hardware_info', '')
            if logMetaStats:
                logger.info(f"System: Remote Hardware Data from Device: {rxNode} Channel: {channel} NodeID:{nodeID} Info:{hardware_info}")
        except Exception as e:
            logger.debug(f"System: REMOTE_HARDWARE_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # ADMIN_APP - Track admin packets 🚨
    if packet_type == 'ADMIN_APP':
        try:
            if debugMetadata and 'ADMIN_APP' not in metadataFilter:
                print(f"DEBUG ADMIN_APP: {packet}\n\n")
            # if not a bot ID track it
            if nodeID != globals().get(f'myNodeNum{rxNode}') and nodeID != 0:
                packet_info = {'nodeID': nodeID, 'timestamp': time.time(), 'device': rxNode, 'channel': channel}
                # if not a bot ID track it
                if nodeID != globals().get(f'myNodeNum{rxNode}') and nodeID != 0:
                    meshLeaderboard['adminPackets'].append(packet_info)
                if len(meshLeaderboard['adminPackets']) > 10:
                    meshLeaderboard['adminPackets'].pop(0)
                if logMetaStats:
                    logger.info(f"System: 🚨 Admin packet detected from Device: {rxNode} Channel: {channel} NodeID:{nodeID} ShortName:{get_name_from_number(nodeID, 'short', rxNode)}")
        except Exception as e:
            logger.debug(f"System: ADMIN_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # ROUTING_APP - meta for logs
    if packet_type == 'ROUTING_APP':
        try:
            if debugMetadata and 'ROUTING_APP' not in metadataFilter:
                print(f"DEBUG ROUTING_APP: {packet}\n\n")
            routing_data = packet['decoded']['routing']

            # Meshtastic Python/client can surface this field as errorReason or error_reason.
            error_reason = routing_data.get('errorReason', routing_data.get('error_reason', ''))
            if _significant_routing_error(error_reason):
                requester_node = packet.get('from', nodeID)
                requester_id = packet.get('fromId', '')
                target_node = packet.get('to', 0)
                request_id = packet.get('decoded', {}).get('requestId', packet.get('decoded', {}).get('request_id', 0))
                pki_hint = PKI_ROUTING_ERROR_HINTS.get(error_reason, 'No playbook entry yet. Check node public keys/NodeInfo sync and firmware versions on both peers.')

                # Standardized PKI routing failure log with source/target context for triage.
                if str(error_reason).startswith('PKI_'):
                    logger.warning(
                        f"System: PKI Routing Error Device:{rxNode} Channel:{channel} Reason:{error_reason} "
                        f"RequesterNode:{requester_node} RequesterID:{requester_id} "
                        f"RequesterShort:{get_name_from_number(requester_node, 'short', rxNode)} "
                        f"TargetNode:{target_node} RequestId:{request_id} Guidance:{pki_hint}"
                    )
                    if error_reason == 'PKI_UNKNOWN_PUBKEY' and requester_node and requester_node != nodeID:
                        _request_nodeinfo_exchange(requester_node, rxNode)
                elif logMetaStats:
                    level = logger.warning if 'RATE_LIMIT' in str(error_reason).upper() else logger.info
                    level(
                        f"System: ROUTING_APP Error Device:{rxNode} Channel:{channel} Reason:{error_reason} "
                        f"RequesterNode:{requester_node} TargetNode:{target_node} RequestId:{request_id}"
                    )
        except Exception as e:
            logger.debug(f"System: ROUTING_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")
    
    
    # IP_TUNNEL_APP - Track tunneling packets 🚨
    if packet_type == 'IP_TUNNEL_APP':
        try:
            if debugMetadata and 'IP_TUNNEL_APP' not in metadataFilter:
                print(f"DEBUG IP_TUNNEL_APP: {packet}\n\n")
            packet_info = {'nodeID': nodeID, 'timestamp': time.time(), 'device': rxNode, 'channel': channel}
            meshLeaderboard['tunnelPackets'].append(packet_info)
            if len(meshLeaderboard['tunnelPackets']) > 10:
                meshLeaderboard['tunnelPackets'].pop(0)
            if logMetaStats:
                logger.info(f"System: 🚨 IP Tunnel packet detected from Device: {rxNode} Channel: {channel} NodeID:{nodeID} ShortName:{get_name_from_number(nodeID, 'short', rxNode)}")
        except Exception as e:
            logger.debug(f"System: IP_TUNNEL_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # SERIAL_APP

    # STORE_FOWARD_APP

    # RANGE_TEST_APP

    # COMPRESSED_TEXT_APP

    # ATTAK_APP

    # SERIAL_APP

    # NODE_DB_APP

    # RTTTL_APP

    # STORE_AND_FORWARD_APP

    # DEBUG_APP

    # RANGEREPORT_APP

    # CENSUS_APP

    # AUDIO_APP - Track audio/voice packets ☎️
    if packet_type == 'AUDIO_APP':
        try:
            if debugMetadata and 'AUDIO_APP' not in metadataFilter:
                print(f"DEBUG AUDIO_APP: {packet}\n\n")
            packet_info = {'nodeID': nodeID, 'timestamp': time.time(), 'device': rxNode, 'channel': channel}
            meshLeaderboard['audioPackets'].append(packet_info)
            if len(meshLeaderboard['audioPackets']) > 10:
                meshLeaderboard['audioPackets'].pop(0)
            if logMetaStats:
                logger.info(f"System: ☎️ Audio packet detected from Device: {rxNode} Channel: {channel} NodeID:{nodeID} ShortName:{get_name_from_number(nodeID, 'short', rxNode)}")
        except Exception as e:
            logger.debug(f"System: AUDIO_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    # SIMULATOR_APP still present = tunnel envelope could not be unwrapped
    if packet_type == 'SIMULATOR_APP':
        try:
            if debugMetadata and 'SIMULATOR_APP' not in metadataFilter:
                print(f"DEBUG SIMULATOR_APP: {packet}\n\n")
            if logSimulatorPackets:
                logger.debug(
                    f"System: Sim/MQTT tunnel not unwrapped ({inner_port}) "
                    f"Device:{rxNode} Ch:{channel} NodeID:{nodeID} "
                    f"Short:{get_name_from_number(nodeID, 'short', rxNode)}"
                )
        except Exception as e:
            logger.debug(f"System: SIMULATOR_APP decode error: Device: {rxNode} Channel: {channel} {e} packet {packet}")

    return True

def noisyTelemetryCheck():
    global positionMetadata
    if len(positionMetadata) == 0:
        return
    # sort the positionMetadata by packetCount
    sorted_positionMetadata = dict(sorted(positionMetadata.items(), key=lambda item: item[1].get('packetCount', 0), reverse=True))
    top_three = list(sorted_positionMetadata.items())[:3]
    for nodeID, data in top_three:
        if data.get('packetCount', 0) > noisyTelemetryLimit:
            logger.warning(f"System: Noisy Telemetry Detected from NodeID:{nodeID} ShortName:{get_name_from_number(nodeID, 'short', 1)} Packets:{data.get('packetCount', 0)}")
            # reset the packet count for the node
            positionMetadata[nodeID]['packetCount'] = 0

def saveLeaderboard():
    # Atomic write: tmp + replace, so a crash never leaves an empty/truncated pickle.
    global meshLeaderboard
    path = _mesh_leaderboard_pkl_path()
    tmp_path = f"{path}.tmp"
    try:
        ensure_parent_dir(path)
        with open(tmp_path, "wb") as f:
            pickle.dump(meshLeaderboard, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        if logMetaStats:
            logger.debug(f"System: Mesh Leaderboard saved to {path}")
        return True
    except OSError as e:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        logger.warning(
            f"System: Error saving Mesh Leaderboard to {path}: {e}. "
            "Prüfe Schreibrechte auf data/ (z. B. sudo chown -R <bot-user>:<bot-user> data/ oder etc/set-permissions.sh)."
        )
        return False
    except Exception as e:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        logger.warning(f"System: Error saving Mesh Leaderboard to {path}: {e}")
        return False

def loadLeaderboard():
    global meshLeaderboard
    path = _mesh_leaderboard_pkl_path()

    def _fresh() -> None:
        initializeMeshLeaderboard()
        sync_leaderboard_from_nodedb()

    try:
        if os.path.getsize(path) == 0:
            # Truncated/empty file (e.g. crash mid-write before atomic save).
            logger.info(
                f"System: Mesh Leaderboard empty at {path}, starting fresh"
            )
            try:
                os.unlink(path)
            except OSError:
                pass
            _fresh()
            return
        with open(path, "rb") as f:
            loaded = pickle.load(f)
        if not isinstance(loaded, dict):
            logger.warning(
                f"System: Mesh Leaderboard at {path} has unexpected type "
                f"{type(loaded).__name__}, starting fresh"
            )
            _fresh()
            return
        # Merge with current default structure to add any new keys
        initializeMeshLeaderboard()  # sets meshLeaderboard to default structure
        for k, v in loaded.items():
            meshLeaderboard[k] = v
        sync_leaderboard_from_nodedb()
        if logMetaStats:
            logger.debug(f"System: Mesh Leaderboard loaded from {path}")
    except FileNotFoundError:
        if logMetaStats:
            logger.debug(f"System: No existing Mesh Leaderboard at {path}, starting fresh")
        _fresh()
    except (EOFError, pickle.UnpicklingError) as e:
        # "Ran out of input" / corrupt pickle — recover quietly, rewrite on next save.
        logger.info(
            f"System: Mesh Leaderboard unreadable at {path} ({e}), starting fresh"
        )
        try:
            os.unlink(path)
        except OSError:
            pass
        _fresh()
    except Exception as e:
        logger.warning(f"System: Error loading Mesh Leaderboard: {e}")
        _fresh()

def get_mesh_leaderboard(msg, fromID, deviceID):
    """Get formatted leaderboard of extreme mesh metrics"""
    global meshLeaderboard
    result = "📊 Bestenliste 📊\n"

    if "reset" in msg.lower() and isNodeAdmin(fromID):
        if not is_authenticated_admin(fromID):
            return ADMIN_AUTH_REFUSED
        initializeMeshLeaderboard()
        return "✅ Bestenliste wurde zurückgesetzt."

    sync_leaderboard_from_nodedb()

    # Lowest battery
    if meshLeaderboard['lowestBattery']['nodeID']:
        nodeID = meshLeaderboard['lowestBattery']['nodeID']
        value = round(meshLeaderboard['lowestBattery']['value'], 1)
        result += f"🪫 Niedrigster Akku: {value}% {get_name_from_number(nodeID, 'short', 1)}\n"
    
    # Longest uptime
    if meshLeaderboard['longestUptime']['nodeID']:
        nodeID = meshLeaderboard['longestUptime']['nodeID']
        value = meshLeaderboard['longestUptime']['value']
        result += f"🕰️ Längste Laufzeit: {getPrettyTime(value)} {get_name_from_number(nodeID, 'short', 1)}\n"
    
    # Fastest speed
    if meshLeaderboard['fastestSpeed']['nodeID']:
        nodeID = meshLeaderboard['fastestSpeed']['nodeID']
        value_kmh = round(meshLeaderboard['fastestSpeed']['value'], 1)
        value_mph = round(value_kmh / 1.60934, 1)
        if use_metric:
            result += f"🚓 Höchstgeschw.: {value_kmh} km/h {get_name_from_number(nodeID, 'short', 1)}\n"
        else:
            result += f"🚓 Höchstgeschw.: {value_mph} mph {get_name_from_number(nodeID, 'short', 1)}\n"

    # Tallest node
    if meshLeaderboard['tallestNode']['nodeID']:
        nodeID = meshLeaderboard['tallestNode']['nodeID']
        value_m = meshLeaderboard['tallestNode']['value']
        value_ft = round(value_m * 3.28084, 0)
        if use_metric:
            result += f"🪜 Höchster Knoten: {int(round(value_m, 0))}m {get_name_from_number(nodeID, 'short', 1)}\n"
        else:
            result += f"🪜 Höchster Knoten: {int(value_ft)}ft {get_name_from_number(nodeID, 'short', 1)}\n"
    
    # Highest altitude
    if meshLeaderboard['highestAltitude']['nodeID']:
        nodeID = meshLeaderboard['highestAltitude']['nodeID']
        value_m = meshLeaderboard['highestAltitude']['value']
        value_ft = round(value_m * 3.28084, 0)
        if use_metric:
            result += f"🚀 Höchste Flughöhe: {int(round(value_m, 0))}m {get_name_from_number(nodeID, 'short', 1)}\n"
        else:
            result += f"🚀 Höchste Flughöhe: {int(value_ft)}ft {get_name_from_number(nodeID, 'short', 1)}\n"

    # Fastest airspeed
    if meshLeaderboard['fastestAirSpeed']['nodeID']:
        nodeID = meshLeaderboard['fastestAirSpeed']['nodeID']
        value_kmh = round(meshLeaderboard['fastestAirSpeed']['value'], 1)
        value_mph = round(value_kmh / 1.60934, 1)
        if use_metric:
            result += f"✈️ Höchste Fluggeschw.: {value_kmh} km/h {get_name_from_number(nodeID, 'short', 1)}\n"
        else:
            result += f"✈️ Höchste Fluggeschw.: {value_mph} mph {get_name_from_number(nodeID, 'short', 1)}\n"
    
    # Coldest temperature
    if meshLeaderboard['coldestTemp']['nodeID']:
        nodeID = meshLeaderboard['coldestTemp']['nodeID']
        value_c = round(meshLeaderboard['coldestTemp']['value'], 1)
        value_f = round((value_c * 9/5) + 32, 1)
        if use_metric:
            result += f"🥶 Kälteste: {value_c}°C {get_name_from_number(nodeID, 'short', 1)}\n"
        else:
            result += f"🥶 Kälteste: {value_f}°F {get_name_from_number(nodeID, 'short', 1)}\n"
    
    # Hottest temperature
    if meshLeaderboard['hottestTemp']['nodeID']:
        nodeID = meshLeaderboard['hottestTemp']['nodeID']
        value_c = round(meshLeaderboard['hottestTemp']['value'], 1)
        value_f = round((value_c * 9/5) + 32, 1)
        if use_metric:
            result += f"🥵 Wärmste: {value_c}°C {get_name_from_number(nodeID, 'short', 1)}\n"
        else:
            result += f"🥵 Wärmste: {value_f}°F {get_name_from_number(nodeID, 'short', 1)}\n"
    
    # Worst air quality
    if meshLeaderboard['worstAirQuality']['nodeID']:
        nodeID = meshLeaderboard['worstAirQuality']['nodeID']
        value = round(meshLeaderboard['worstAirQuality']['value'], 1)
        result += f"💨 Schlechteste Luft: {value} {get_name_from_number(nodeID, 'short', 1)}\n"

    # Weakest RF
    if meshLeaderboard['weakestDBm']['nodeID'] is not None:
        nodeID = meshLeaderboard['weakestDBm']['nodeID']
        value = meshLeaderboard['weakestDBm']['value']
        result += f"📶 Schwächstes RF: {value} dBm {get_name_from_number(nodeID, 'short', 1)}\n"

    # Best RF
    if meshLeaderboard['highestDBm']['nodeID'] is not None:
        nodeID = meshLeaderboard['highestDBm']['nodeID']
        value = meshLeaderboard['highestDBm']['value']
        result += f"📶 Bestes RF: {value} dBm {get_name_from_number(nodeID, 'short', 1)}\n"

    # Most Telemetry Messages
    if 'nodeTMessageCounts' in meshLeaderboard and meshLeaderboard['mostTMessages']['nodeID'] is not None:
        nodeID = meshLeaderboard['mostTMessages']['nodeID']
        value = meshLeaderboard['mostTMessages']['value']
        result += f"📊 Meiste Telemetrie: {value} {get_name_from_number(nodeID, 'short', 1)}\n"

    # Most Emojis
    if meshLeaderboard.get('mostEmojis', {}).get('nodeID') is not None:
        nodeID = meshLeaderboard['mostEmojis']['nodeID']
        value = meshLeaderboard['mostEmojis']['value']
        result += f"🤪 Meiste Emojis: {value} {get_name_from_number(nodeID, 'short', 1)}\n"
    
    # Most Messages
    if 'nodeMessageCounts' in meshLeaderboard and meshLeaderboard['mostMessages']['nodeID'] is not None:
        nodeID = meshLeaderboard['mostMessages']['nodeID']
        value = meshLeaderboard['mostMessages']['value']
        result += f"💬 Meiste Nachrichten: {value} {get_name_from_number(nodeID, 'short', 1)}\n"

    # Most WiFi devices seen
    if meshLeaderboard.get('mostPaxWiFi', {}).get('nodeID'):
        nodeID = meshLeaderboard['mostPaxWiFi']['nodeID']
        value = meshLeaderboard['mostPaxWiFi']['value']
        result += f"📶 PAX Wifi: {value} {get_name_from_number(nodeID, 'short', 1)}\n"

    # Most BLE devices seen
    if meshLeaderboard.get('mostPaxBLE', {}).get('nodeID'):
        nodeID = meshLeaderboard['mostPaxBLE']['nodeID']
        value = meshLeaderboard['mostPaxBLE']['value']
        result += f"📲 PAX BLE: {value} {get_name_from_number(nodeID, 'short', 1)}\n"
    
    # Special packet detections
    if len(meshLeaderboard['adminPackets']) > 0:
        result += f"🚨 Admin-Pakete: {len(meshLeaderboard['adminPackets'])}\n"
    
    if len(meshLeaderboard['tunnelPackets']) > 0:
        result += f"🚨 Tunnel-Pakete: {len(meshLeaderboard['tunnelPackets'])}\n"
    
    if len(meshLeaderboard['audioPackets']) > 0:
        result += f"☎️ Audio-Pakete: {len(meshLeaderboard['audioPackets'])}\n"
    
    unwrap_n = meshLeaderboard.get("simTunnelUnwrapCount", 0)
    if unwrap_n > 0:
        result += f"📡 MQTT/Sim-Tunnel aufgeklappt: {unwrap_n}\n"

    result = result.strip()
    
    if result == "📊 Bestenliste 📊\n":
        result += (
            "Noch keine Rekorde — weiter funken! 📡\n"
            "Firmware 2.7+: „Broadcast Device Metrics“ in der Telemetrie aktivieren."
        )
    
    return result

def get_sysinfo(nodeID=0, deviceID=1):
    # Get the system telemetry data for return on the sysinfo command
    raw = displayNodeTelemetry(
        nodeID, deviceID, userRequested=True, include_packets=False
    )
    if raw == -1:
        return "Telemetrie wird gesammelt — bitte gleich erneut versuchen ⏳"
    # No LocalStats yet → same wait message as before (was keyed off numPacketsTx:0).
    if int(localTelemetryData[deviceID].get("numPacketsTx", 0) or 0) == 0:
        return "Telemetrie wird gesammelt — bitte gleich erneut versuchen ⏳"
    stats = str(raw).replace("Telemetry", "Int") + " 🤖👀" + str(len(seenNodes))
    return f"📊{stats}"


def format_sysinfo_portal_line() -> str:
    """Optional Portal line for !sysinfo from [webAdmin] publicUrl."""
    try:
        import modules.settings as st
    except Exception:
        return ""
    base = (getattr(st, "web_admin_public_url", "") or "").strip().rstrip("/")
    if not base:
        return ""
    return f"Portal: {base}"

async def handleSignalWatcher():
    from modules.radio import signalWatcher
    from modules.settings import sigWatchBroadcastCh, sigWatchBroadcastInterface, lastHamLibAlert
    # monitor rigctld for signal strength and frequency
    while True:
        msg =  await signalWatcher()
        if msg != ERROR_FETCHING_DATA and msg is not None:
            logger.debug(f"System: Detected Alert from Hamlib {msg}")
            
            # check we are not spammig the channel limit messages to once per minute
            if time.time() - lastHamLibAlert > 60:
                lastHamLibAlert = time.time()
                # if sigWatchBrodcastCh list contains multiple channels, broadcast to all
                if type(sigWatchBroadcastCh) is list:
                    for ch in sigWatchBroadcastCh:
                        if antiSpam and ch != publicChannel:
                            send_message(msg, int(ch), 0, sigWatchBroadcastInterface)
                        else:
                            logger.warning(f"System: antiSpam prevented Alert from Hamlib {msg}")
                else:
                    if antiSpam and sigWatchBroadcastCh != publicChannel:
                        send_message(msg, int(sigWatchBroadcastCh), 0, sigWatchBroadcastInterface)
                    else:
                        logger.warning(f"System: antiSpam prevented Alert from Hamlib {msg}")

        await asyncio.sleep(1)
        pass

async def handleFileWatcher():
    global lastFileAlert
    # monitor the file system for changes
    while True:
        msg =  await watch_file()
        if msg != ERROR_FETCHING_DATA and msg is not None:
            logger.debug(f"System: Detected Alert from FileWatcher on file {file_monitor_file_path}")
            
            # check we are not spammig the channel limit messages to once per minute
            if time.time() - lastFileAlert > 60:
                lastFileAlert = time.time()
                # if fileWatchBroadcastCh list contains multiple channels, broadcast to all
                if type(file_monitor_broadcastCh) is list:
                    for ch in file_monitor_broadcastCh:
                        if antiSpam and int(ch) != publicChannel:
                            send_message(msg, int(ch), 0, 1)
                            if multiple_interface:
                                for i in range(2, 10):
                                    if globals().get(f'interface{i}_enabled'):
                                        send_message(msg, int(ch), 0, i)
                        else:
                            logger.warning(f"System: antiSpam prevented Alert from FileWatcher")
                else:
                    if antiSpam and file_monitor_broadcastCh != publicChannel:
                        send_message(msg, int(file_monitor_broadcastCh), 0, 1)
                        if multiple_interface:
                            for i in range(2, 10):
                                if globals().get(f'interface{i}_enabled'):
                                    send_message(msg, int(file_monitor_broadcastCh), 0, i)
                    else:
                        logger.warning(f"System: antiSpam prevented Alert from FileWatcher")

        await asyncio.sleep(1)
        pass

async def handleWsjtxWatcher():
    # monitor WSJT-X UDP broadcasts for decode messages
    from modules.radio import wsjtxMsgQueue, wsjtxMonitor, digi_broadcast_allowed
    from modules.settings import sigWatchBroadcastCh, sigWatchBroadcastInterface
    
    # Start the WSJT-X monitor task
    monitor_task = asyncio.create_task(wsjtxMonitor())
    
    while True:
        if wsjtxMsgQueue:
            msg = wsjtxMsgQueue.pop(0)
            logger.debug(f"System: Detected message from WSJT-X: {msg}")
            if not digi_broadcast_allowed("wsjtx"):
                logger.debug("System: WSJT-X broadcast limit reached, message dropped")
                await asyncio.sleep(0.5)
                continue
            
            # Broadcast to configured channels
            if type(sigWatchBroadcastCh) is list:
                for ch in sigWatchBroadcastCh:
                    if antiSpam and int(ch) != publicChannel:
                        send_message(msg, int(ch), 0, sigWatchBroadcastInterface)
                    else:
                        logger.warning(f"System: antiSpam prevented Alert from WSJT-X")
            else:
                if antiSpam and sigWatchBroadcastCh != publicChannel:
                    send_message(msg, int(sigWatchBroadcastCh), 0, sigWatchBroadcastInterface)
                else:
                    logger.warning(f"System: antiSpam prevented Alert from WSJT-X")
        
        await asyncio.sleep(0.5)

async def handleJs8callWatcher():
    # monitor JS8Call TCP API for messages
    from modules.radio import js8callMsgQueue, js8callMonitor, digi_broadcast_allowed
    from modules.settings import sigWatchBroadcastCh, sigWatchBroadcastInterface
    
    # Start the JS8Call monitor task
    monitor_task = asyncio.create_task(js8callMonitor())
    
    while True:
        if js8callMsgQueue:
            msg = js8callMsgQueue.pop(0)
            logger.debug(f"System: Detected message from JS8Call: {msg}")
            if not digi_broadcast_allowed("js8call"):
                logger.debug("System: JS8Call broadcast limit reached, message dropped")
                await asyncio.sleep(0.5)
                continue
            
            # Broadcast to configured channels
            if type(sigWatchBroadcastCh) is list:
                for ch in sigWatchBroadcastCh:
                    if antiSpam and int(ch) != publicChannel:
                        send_message(msg, int(ch), 0, sigWatchBroadcastInterface)
                    else:
                        logger.warning(f"System: antiSpam prevented Alert from JS8Call")
            else:
                if antiSpam and sigWatchBroadcastCh != publicChannel:
                    send_message(msg, int(sigWatchBroadcastCh), 0, sigWatchBroadcastInterface)
                else:
                    logger.warning(f"System: antiSpam prevented Alert from JS8Call")
        
        await asyncio.sleep(0.5)

async def retry_interface(nodeID):
    global retry_int1, retry_int2, retry_int3, retry_int4, retry_int5, retry_int6, retry_int7, retry_int8, retry_int9
    global max_retry_count1, max_retry_count2, max_retry_count3, max_retry_count4, max_retry_count5, max_retry_count6, max_retry_count7, max_retry_count8, max_retry_count9

    if nodeID in _interface_reconnecting:
        return
    _interface_reconnecting.add(nodeID)

    if dont_retry_disconnect:
        logger.critical(f"System: dont_retry_disconnect is set, not retrying interface{nodeID}")
        _interface_reconnecting.discard(nodeID)
        exit_handler()

    globals()[f"retry_int{nodeID}"] = True
    iface = globals().get(f"interface{nodeID}")
    if iface is not None:
        try:
            iface.close()
        except Exception as e:
            logger.error(f"System: closing interface{nodeID}: {e}")
    globals()[f"interface{nodeID}"] = None

    globals()[f"max_retry_count{nodeID}"] -= 1
    remaining = globals()[f"max_retry_count{nodeID}"]
    logger.warning(
        f"System: Reconnecting interface{nodeID} in 15s "
        f"({remaining} attempt(s) left before exit)"
    )
    if remaining <= 0:
        logger.critical(f"System: Max retry count reached for interface{nodeID}")
        _interface_reconnecting.discard(nodeID)
        exit_handler()

    await asyncio.sleep(15)

    try:
        globals()[f"interface{nodeID}"] = open_mesh_interface(nodeID)
        try:
            globals()[f"myNodeNum{nodeID}"] = globals()[f"interface{nodeID}"].getMyNodeInfo()["num"]
        except Exception as e:
            logger.warning(f"System: myNodeNum{nodeID} after reconnect: {e}")
        try:
            refresh_channel_cache()
        except Exception:
            pass
        globals()[f"max_retry_count{nodeID}"] = interface_retry_count
        globals()[f"retry_int{nodeID}"] = False
        host_hint = ""
        if globals().get(f"interface{nodeID}_type") == "tcp":
            h, p = _tcp_host_port_for_interface(nodeID)
            host_hint = f" @ {h}:{p}"
        logger.info(f"System: Interface{nodeID} reconnected{host_hint}")
        _ndb.populate_from_interface(globals().get(f"interface{nodeID}"))
        try:
            from modules import mqtt_listener

            mqtt_listener.retry_after_interface_reconnect()
        except Exception as e:
            logger.debug(f"System: mqtt_listener reconnect retry failed: {e}")
    except Exception as e:
        logger.error(f"System: Error reopening interface{nodeID}: {e}")
        globals()[f"retry_int{nodeID}"] = True
    finally:
        _interface_reconnecting.discard(nodeID)

handleSentinel_spotted = []
handleSentinel_loop = 0
async def handleSentinel(deviceID):
    global handleSentinel_spotted, handleSentinel_loop
    detectedNearby = None
    resolution = "unknown"

    closest_nodes = await get_closest_nodes(deviceID, returnCount=10)
    #logger.debug(f"handleSentinel: closest_nodes={closest_nodes}")

    if not closest_nodes or closest_nodes == ERROR_FETCHING_DATA:
        return

    # Find any watched node inside or outside the zone
    for node in closest_nodes:
        node_id = node['id']
        distance = node['distance']

        if str(node_id) in sentryIgnoreList:
            continue
        # Neue Nodes lösen erst aus, wenn der Bot sie seit 10 Minuten kennt
        if not node_known_long_enough(node_id):
            continue
        # frei wählbare Namen: ohne Steuerzeichen, höchstens 40 Byte
        _long_n = clean_node_name(get_name_from_number(node_id, 'long', deviceID))
        _short_n = clean_node_name(get_name_from_number(node_id, 'short', deviceID))
        # Message conditions
        if distance >= sentry_radius and str(node_id) and str(node_id) in sentryWatchList:
            # Outside zone
            detectedNearby = f"{_long_n}, {_short_n}, {node_id}, {decimal_to_hex(node_id)} at {sentry_distance_text(distance)} (OUTSIDE ZONE)"
        elif distance <= sentry_radius and str(node_id) not in sentryWatchList:
            # Inside the zone
            detectedNearby = f"{_long_n}, {_short_n}, {node_id}, {decimal_to_hex(node_id)} at {sentry_distance_text(distance)} (INSIDE ZONE)"

    #logger.debug(f"handleSentinel: loop={handleSentinel_loop}/{sentry_holdoff}, detectedNearby={detectedNearby} closest_nodes={closest_nodes}")
    if detectedNearby:
        handleSentinel_loop += 1
        #logger.debug(f"handleSentinel: detectedNearby={detectedNearby}, loop={handleSentinel_loop}/{sentry_holdoff}")
        if handleSentinel_loop >= sentry_holdoff:
            # Limit über alle Nodes (höchstens 4 Sentry-Meldungen je 30 min)
            if not auto_alert_allowed("sentry"):
                logger.debug(f"System: Sentry alert limit reached, skip: {detectedNearby}")
                handleSentinel_loop = 0
                return
            # Get resolution if available
            if positionMetadata and node_id in positionMetadata:
                metadata = positionMetadata[node_id]
                if metadata.get('precisionBits') is not None:
                    resolution = metadata.get('precisionBits')
            # Send message alert
            logger.warning(f"System: {detectedNearby} on Interface{deviceID} Accuracy is {resolution}bits")
            send_message(f"Sentry{deviceID}: {detectedNearby}", secure_channel, 0, secure_interface)
            
            # Send email alerts
            if enableSMTP and email_sentry_alerts:
                for email in sysopEmails:
                    send_email(email, f"Sentry{deviceID}: {detectedNearby}")

            # Execute external script alerts
            if cmdShellSentryAlerts and distance <= sentry_radius:
                # inside zone
                call_external_script('', script=sentryAlertNear)
                logger.info(f"System: Sentry Script Alert {sentryAlertNear} for NodeID:{node_id} on Interface{deviceID}")
            elif cmdShellSentryAlerts and distance >= sentry_radius:
                # outside zone
                call_external_script('', script=sentryAlertFar)
                logger.info(f"System: Sentry Script Alert {sentryAlertFar} for NodeID:{node_id} on Interface{deviceID}")

            handleSentinel_loop = 0 # Loop reset
    else:
        handleSentinel_loop = 0  # Reset if nothing detected

async def process_vox_queue():
    # process the voxMsgQueue
    from modules.settings import sigWatchBroadcastCh, sigWatchBroadcastInterface, voxMsgQueue
    items_to_process = voxMsgQueue[:]
    voxMsgQueue.clear()
    if len(items_to_process) > 0:
        logger.debug(f"System: Processing {len(items_to_process)} items in voxMsgQueue")
        for item in items_to_process:
            message = item
            for channel in sigWatchBroadcastCh:
                if antiSpam and int(channel) != publicChannel:
                    send_message(message, int(channel), 0, sigWatchBroadcastInterface)

async def handleTTS():
    from modules.radio import generate_and_play_tts, available_voices
    from modules.settings import ttsnoWelcome, tts_read_queue
    logger.debug("System: Handle TTS started")
    if not ttsnoWelcome:
        logger.debug("System: Playing TTS welcome message to disable set 'ttsnoWelcome = True' in settings.ini")
        await generate_and_play_tts("Hey its Cheerpy! Thanks for using Meshing-Around on Meshtasstic!", available_voices[0])
    try:
        while True:
            if tts_read_queue:
                tts_read = tts_read_queue.pop(0)
                voice = available_voices[0]
                # ensure the tts_read ends with a punctuation mark
                if not tts_read.endswith(('.', '!', '?')):
                    tts_read += '.'
                try:
                    await generate_and_play_tts(tts_read, voice)
                except Exception as e:
                    logger.error(f"System: TTShandler error: {e}")
            await asyncio.sleep(1)
    except Exception as e:
        logger.critical(f"System: handleTTS crashed: {e}")

async def watchdog():
    global localTelemetryData, retry_int1, retry_int2, retry_int3, retry_int4, retry_int5, retry_int6, retry_int7, retry_int8, retry_int9
    logger.debug("System: Watchdog started")
    wd_last_logged_minute = -1
    while True:
        await asyncio.sleep(20)
        now = datetime.now()

        # Local bot ChUtil%/AirTx% for the activity chart (node cache read, no mesh TX).
        try:
            from modules.local_util import sample_local_util

            sample_local_util()
        except Exception as e:
            logger.debug(f"System: local util sample skipped: {e}")

        # LoRa In/Out from LocalStats deltas (cache + active own-node API poll, no LoRa TX).
        try:
            from modules.link_status import request_local_stats_poll, sample_lora_tx_from_system

            sample_lora_tx_from_system()
            request_local_stats_poll()
        except Exception as e:
            logger.debug(f"System: lora tx sample skipped: {e}")

        if now.minute % 20 == 0 and now.minute != wd_last_logged_minute:
            # perform memory cleanup every 10 minutes
            cleanup_memory()
            wd_last_logged_minute = now.minute

        # check all interfaces
        for i in range(1, 10):
            interface = globals().get(f'interface{i}')
            int_enabled = globals().get(f'interface{i}_enabled')
            if not int_enabled:
                continue

            if globals().get(f'retry_int{i}'):
                if i not in _interface_reconnecting:
                    try:
                        await retry_interface(i)
                    except Exception as e:
                        logger.error(f"System: retrying interface{i}: {e}")
                continue

            if interface is not None:
                try:
                    firmware = getNodeFirmware(0, i)
                except Exception as e:
                    logger.error(
                        f"System: interface{i} not responding ({e}), scheduling reconnect"
                    )
                    mark_interface_for_retry(i, "health check failed")
                    continue

                if sentry_enabled:
                    await handleSentinel(i)

                handleMultiPing(0, i)

                if usAlerts or checklist_enabled or (enableDEalerts and deAlertAutoBroadcast):
                    handleAlertBroadcast(i)

                if blitz_watch_enabled and location_enabled:
                    try:
                        from modules.blitzwatch import handleBlitzWatch

                        handleBlitzWatch(i)
                    except Exception as e:
                        logger.error(f"System: Blitzwatch error: {e}")

                intData = displayNodeTelemetry(0, i)
                if intData != -1 and localTelemetryData[0][f'lastAlert{i}'] != intData:
                    logger.debug(intData + f" Firmware:{firmware}")
                    localTelemetryData[0][f'lastAlert{i}'] = intData
        
        # Antennenpflege: offene Übertragungen an den Webadmin erneut versuchen
        # (eigener Takt + Hintergrund-Thread, blockiert die Schleife nicht)
        if antenna_enabled:
            try:
                from modules.antenna import sync_tick

                sync_tick()
            except Exception as e:
                logger.error(f"System: Antenna sync error: {e}")

        # check for noisy telemetry
        if noisyNodeLogging:
            noisyTelemetryCheck()

        # vox queue processing
        if voxDetectionEnabled:
            await process_vox_queue()
        
        # check the load_bbsdm flag to reload the BBS messages from disk
        if bbs_enabled and bbsAPI_enabled:
            load_bbsdm()
            load_bbsdb()

        # BBS-DM ACK: expire / NodeDB first delivery / retry (no live radio required for logic)
        if bbs_enabled:
            try:
                from modules.bbstools import bbs_ack_maintenance_tick
                from modules.bbs_group_dm import group_dm_maintenance_tick

                bbs_ack_maintenance_tick(1)
                group_dm_maintenance_tick(1)
            except Exception as e:
                logger.debug(f"System: BBS ACK maintenance tick failed: {e}")

def saveAllData():
    try:
        # Save BBS data if enabled
        if bbs_enabled:
            save_bbsdb()
            save_bbsdm()
            logger.debug("Persistence: BBS data saved")

        if polls_enabled:
            save_polls()
            logger.debug("Persistence: Polls data saved")

        # Save leaderboard data if enabled
        if logMetaStats:
            sync_leaderboard_from_nodedb()
            if saveLeaderboard():
                logger.debug("Persistence: Leaderboard data saved")

        # Save ban list
        if save_bbsBanList():
            logger.debug("Persistence: Ban list saved")

        # Save auto-ban list
        if save_autoBanList():
            logger.debug("Persistence: Auto-ban list saved")

        # Save persistent node DB (only writes when dirty)
        if _ndb.save_nodedb():
            logger.debug("Persistence: NodeDB saved")

        #logger.info("Persistence: Save completed")
    except Exception as e:
        logger.error(f"Persistence: Save error: {e}")

async def dataPersistenceLoop():
    """Data persistence service loop for periodic data saving"""
    logger.debug("Persistence: Loop started")
    while True:
        await asyncio.sleep(dataPersistence_interval)
        saveAllData()
        # Mesh-store retention (N4): same loop; interval gated inside retention_tick.
        try:
            from modules import settings as _settings

            if getattr(_settings, "mesh_store_enabled", False):
                from modules.mesh_store.ingest import retention_tick

                retention_tick(_settings)
        except Exception as e:
            logger.debug(f"Persistence: mesh_store retention tick failed: {e}")

def exit_handler() -> None:
    """Orderly shutdown: close interfaces, persist data, stop the event loop.

    Sets bot_shutting_down first so meshtastic.connection.lost from close()
    does not queue reconnect or emit WARNING (update.sh / systemd SIGINT).
    """
    global bot_shutting_down
    bot_shutting_down = True
    logger.debug(f"System: Closing Autoresponder")
    try:
        if interface1 is not None:
            logger.debug(f"System: Closing Interface1")
            interface1.close()
        if multiple_interface:
            for i in range(2, 10):
                if globals().get(f'interface{i}_enabled'):
                    iface = globals().get(f'interface{i}')
                    if iface is not None:
                        logger.debug(f"System: Closing Interface{i}")
                        iface.close()
    except Exception as e:
        logger.error(f"System: closing: {e}")

    saveAllData()
    try:
        from modules import mqtt_listener

        mqtt_listener.stop()
    except Exception as e:
        logger.debug(f"System: mqtt_listener stop failed: {e}")
    try:
        from modules.mesh_store.ingest import stop_bound_store

        stop_bound_store(timeout=10.0)
    except Exception as e:
        logger.debug(f"System: mesh_store shutdown stop failed: {e}")

    logger.debug(f"System: Exiting")
    asyncLoop.stop()
    asyncLoop.close()
    exit (0)
