# Settings for MeshBot and PongBot
# 2024 Kelly Keeton K7MHI
import configparser
import os

# messages
NO_DATA_NOGPS = "Keine Positionsdaten — hat dein Gerät GPS?"
ERROR_FETCHING_DATA = "Daten konnten nicht abgerufen werden"
WELCOME_MSG = (
    "Hessenbot (Meshhessen) — dein Mesh-Assistent. "
    "Probiere: ping oder cmd? für mehr Befehle."
)
EMERGENCY_RESPONSE = (
    "Hessenbot hat einen möglichen Notruf erkannt und das Mesh-Team informiert."
)
MOTD = "Hessenbot (Meshhessen) — viel Spaß im Funknetz!"
NO_ALERTS = "Keine Warnungen gefunden."

# setup the global variables
SITREP_NODE_COUNT = 3 # number of nodes to report in the sitrep
msg_history = [] # message history for the store and forward feature
bbs_ban_list = [] # list of banned users, imported from config
bbs_admin_list = [] # list of admin users, imported from config
repeater_channels = [] # list of channels to listen on for repeater mode, imported from config
channel_test_enabled = False # reply in-channel to a bare "test" on selected channels
channel_test_channels = [] # channels where the in-channel "test" reply is active
channel_test_modes = "" # "1=long,2=react:👍" — see parse_channel_test_modes()
antiSpam = True # anti-spam feature to prevent flooding public channel
ping_enabled = True # ping feature to respond to pings, ack's etc.
sitrep_enabled = True # sitrep feature to respond to sitreps
lastHamLibAlert = 0 # last alert from hamlib
lastFileAlert = 0 # last alert from file monitor
max_retry_count1 = max_retry_count2 = max_retry_count3 = max_retry_count4 = max_retry_count5 = max_retry_count6 = max_retry_count7 = max_retry_count8 = max_retry_count9 = 4 # default retry count for interfaces
retry_int1 = False
retry_int2 = False
wiki_return_limit = 3 # limit the number of sentences returned off the first paragraph first hit
cmdHistory = [] # list to hold the last commands
seenNodes = [] # list to hold the last seen nodes
cmdHistory = [] # list to hold the command history for lheard and history commands
msg_history = [] # list to hold the message history for the messages command
max_bytes = 200 # Meshtastic has ~237 byte limit, use conservative 200 bytes for message content
voxMsgQueue = [] # queue for VOX detected messages
tts_read_queue = [] # queue for TTS messages
wsjtxMsgQueue = [] # queue for WSJT-X detected messages
js8callMsgQueue = [] # queue for JS8Call detected messages
autoBanlist = [] # list of nodes to autoban for repeated offenses
apiThrottleList = [] # list of nodes to throttle API requests for repeated offenses
# Memory Management Constants
MAX_MSG_HISTORY = 250
MAX_CMD_HISTORY = 250
MAX_SEEN_NODES = 1000
CLEANUP_INTERVAL = 86400 # 24 hours in seconds
# Read the config file, if it does not exist, create basic config file
config = configparser.ConfigParser() 
config_file = "config.ini"

try:
    config.read(config_file, encoding='utf-8')
except Exception as e:
    print(f"System: Error reading config file: {e}")
    # exit if we can't read the config file
    print(f"System: Check the config.ini against config.template file for missing sections or values.")
    print(f"System: Exiting...")
    exit(1)

if config.sections() == []:
    print(f"System: Error reading config file: {config_file} is empty or does not exist.")
    config['interface'] = {'type': 'serial', 'port': "/dev/ttyACM0", 'hostname': '', 'mac': ''}
    config['general'] = {'respond_by_dm_only': 'True', 'defaultChannel': '0', 'motd': MOTD, 'welcome_message': WELCOME_MSG, 'zuluTime': 'False'}
    config.write(open(config_file, 'w', encoding='utf-8'))
    print (f"System: Config file created, check {config_file} or review the config.template")

if 'sentry' not in config:
    config['sentry'] = {'SentryEnabled': 'False', 'SentryChannel': '2', 'SentryHoldoff': '9', 'sentryIgnoreList': '', 'SentryRadius': '100'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'location' not in config:
    config['location'] = {'enabled': 'True', 'lat': '48.50', 'lon': '-123.0', 'fuzzConfigLocation': 'True',}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'bbs' not in config:
    config['bbs'] = {'enabled': 'False', 'bbsdb': 'data/bbsdb.pkl', 'bbs_ban_list': '', 'bbs_admin_list': ''}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'polls' not in config:
    config['polls'] = {'enabled': 'True', 'max_options': '8', 'allow_revote': 'True'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'repeater' not in config:
    config['repeater'] = {'enabled': 'False', 'repeater_channels': ''}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'radioMon' not in config:
    config['radioMon'] = {'enabled': 'False', 'rigControlServerAddress': 'localhost:4532', 'sigWatchBrodcastCh': '2', 'signalDetectionThreshold': '-10', 'signalHoldTime': '10', 'signalCooldown': '5', 'signalCycleLimit': '5'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'messagingSettings' not in config:
    config['messagingSettings'] = {'responseDelay': '0.7', 'splitDelay': '0', 'MESSAGE_CHUNK_SIZE': '160'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'fileMon' not in config:
    config['fileMon'] = {'enabled': 'False', 'file_path': 'alert.txt', 'broadcastCh': '2'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'scheduler' not in config:
    config['scheduler'] = {'enabled': 'False'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'motdBroadcast' not in config:
    config['motdBroadcast'] = {
        'enabled': 'False', 'interface': '1', 'channel': '2',
        'mode': 'day', 'interval': '1', 'time': '09:00',
    }
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'newsBroadcast' not in config:
    config['newsBroadcast'] = {
        'enabled': 'False', 'interface': '1', 'channel': '2',
        'mode': 'hour', 'interval': '6', 'time': '',
    }
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'channelTest' not in config:
    config['channelTest'] = {'enabled': 'False', 'channels': '', 'modes': ''}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'emergencyHandler' not in config:
    config['emergencyHandler'] = {'enabled': 'False', 'alert_channel': '2', 'alert_interface': '1', 'email': ''}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'smtp' not in config:
    config['smtp'] = {'sysopEmails': '', 'enableSMTP': 'False', 'enableImap': 'False'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'checklist' not in config:
    config['checklist'] = {'enabled': 'False', 'checklist_db': 'data/checklist.db'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'qrz' not in config:
    config['qrz'] = {'enabled': 'False', 'qrz_db': 'data/qrz.db', 'qrz_hello_string': 'send CMD or DM me for more info.'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'inventory' not in config:
    config['inventory'] = {'enabled': 'False', 'inventory_db': 'data/inventory.db', 'disable_penny': 'False'}
    config.write(open(config_file, 'w', encoding='utf-8'))

if 'webAdmin' not in config:
    config['webAdmin'] = {
        'enabled': 'False',
        'host': '127.0.0.1',
        'port': '5000',
        'secret_key': '',
        'username': 'admin',
        'password': '',
        'users_db': 'data/web_admin_users.db',
        'alert_file': '',
        'news_file': '',
        'log_dir': '',
        'publicUrl': '',
        'impressumOperator': '',
        'impressumAddress': '',
        'impressumEmail': '',
        'impressumPhone': '',
        'impressumExtra': '',
        'datenschutzExtra': '',
        'api_enabled': 'False',
        'api_token_hash': '',
        'api_token': '',
        'hostNetCheckTarget': '1.1.1.1:443',
        'trustCloudflareHeaders': 'True',
        'securityHeaders': 'True',
        'authFailLog': 'True',
    }
    config.write(open(config_file, 'w', encoding='utf-8'))
else:
    _wa_wrote = False
    if 'publicUrl' not in config['webAdmin']:
        # Bestehende Installationen: Feld für !blitzwatch set / Admin-Einstellungen nachziehen
        config['webAdmin']['publicUrl'] = ''
        _wa_wrote = True
    if 'users_db' not in config['webAdmin']:
        config['webAdmin']['users_db'] = 'data/web_admin_users.db'
        _wa_wrote = True
    if 'hostNetCheckTarget' not in config['webAdmin']:
        config['webAdmin']['hostNetCheckTarget'] = '1.1.1.1:443'
        _wa_wrote = True
    if 'trustCloudflareHeaders' not in config['webAdmin']:
        config['webAdmin']['trustCloudflareHeaders'] = 'True'
        _wa_wrote = True
    if 'securityHeaders' not in config['webAdmin']:
        config['webAdmin']['securityHeaders'] = 'True'
        _wa_wrote = True
    if 'authFailLog' not in config['webAdmin']:
        config['webAdmin']['authFailLog'] = 'True'
        _wa_wrote = True
    if _wa_wrote:
        config.write(open(config_file, 'w', encoding='utf-8'))

_IMPRESSUM_KEYS = (
    'impressumOperator',
    'impressumAddress',
    'impressumEmail',
    'impressumPhone',
    'impressumExtra',
    'datenschutzExtra',
)
if 'webAdmin' in config:
    _imp_added = False
    for _k in _IMPRESSUM_KEYS:
        if _k not in config['webAdmin']:
            config['webAdmin'][_k] = ''
            _imp_added = True
    if _imp_added:
        config.write(open(config_file, 'w', encoding='utf-8'))

if 'webAdmin' in config:
    # Service-API: Enable-Flag + Token-Hash; Legacy-Klartext einmalig migrieren
    from modules.service_api import migrate_plaintext_token_if_needed

    if migrate_plaintext_token_if_needed(config):
        config.write(open(config_file, 'w', encoding='utf-8'))


if 'location' not in config:
    config['location'] = {'locations_db': 'data/locations.db', 'public_location_admin_manage': 'False', 'delete_public_locations_admins_only': 'False'}
    config.write(open(config_file, 'w', encoding='utf-8'))

# interface1 settings
interface1_type = config['interface'].get('type', 'serial')
port1 = config['interface'].get('port', '')
hostname1 = config['interface'].get('hostname', '')
mac1 = config['interface'].get('mac', '')
interface1_enabled = True # gotta have at least one interface

# interface2 settings
if 'interface2' in config:
    interface2_type = config['interface2'].get('type', 'serial')
    port2 = config['interface2'].get('port', '')
    hostname2 = config['interface2'].get('hostname', '')
    mac2 = config['interface2'].get('mac', '')
    interface2_enabled = config['interface2'].getboolean('enabled', False)
else:
    interface2_enabled = False

# interface3 settings
if 'interface3' in config:
    interface3_type = config['interface3'].get('type', 'serial')
    port3 = config['interface3'].get('port', '')
    hostname3 = config['interface3'].get('hostname', '')
    mac3 = config['interface3'].get('mac', '')
    interface3_enabled = config['interface3'].getboolean('enabled', False)
else:
    interface3_enabled = False

# interface4 settings
if 'interface4' in config:
    interface4_type = config['interface4'].get('type', 'serial')
    port4 = config['interface4'].get('port', '')
    hostname4 = config['interface4'].get('hostname', '')
    mac4 = config['interface4'].get('mac', '')
    interface4_enabled = config['interface4'].getboolean('enabled', False)
else:
    interface4_enabled = False

# interface5 settings
if 'interface5' in config:
    interface5_type = config['interface5'].get('type', 'serial')
    port5 = config['interface5'].get('port', '')
    hostname5 = config['interface5'].get('hostname', '')
    mac5 = config['interface5'].get('mac', '')
    interface5_enabled = config['interface5'].getboolean('enabled', False)
else:
    interface5_enabled = False

# interface6 settings
if 'interface6' in config:
    interface6_type = config['interface6'].get('type', 'serial')
    port6 = config['interface6'].get('port', '')
    hostname6 = config['interface6'].get('hostname', '')
    mac6 = config['interface6'].get('mac', '')
    interface6_enabled = config['interface6'].getboolean('enabled', False)
else:
    interface6_enabled = False

# interface7 settings
if 'interface7' in config:
    interface7_type = config['interface7'].get('type', 'serial')
    port7 = config['interface7'].get('port', '')
    hostname7 = config['interface7'].get('hostname', '')
    mac7 = config['interface7'].get('mac', '')
    interface7_enabled = config['interface7'].getboolean('enabled', False)
else:
    interface7_enabled = False

# interface8 settings
if 'interface8' in config:
    interface8_type = config['interface8'].get('type', 'serial')
    port8 = config['interface8'].get('port', '')
    hostname8 = config['interface8'].get('hostname', '')
    mac8 = config['interface8'].get('mac', '')
    interface8_enabled = config['interface8'].getboolean('enabled', False)
else:
    interface8_enabled = False

# interface9 settings
if 'interface9' in config:
    interface9_type = config['interface9'].get('type', 'serial')
    port9 = config['interface9'].get('port', '')
    hostname9 = config['interface9'].get('hostname', '')
    mac9 = config['interface9'].get('mac', '')
    interface9_enabled = config['interface9'].getboolean('enabled', False)
else:
    interface9_enabled = False

def read_warning_settings(cfg) -> dict:
    """[warnings] und [warnIngest] lesen (Attributname → Wert).

    Warnspeicher für externe Warnquellen (DAB+-Gateways). Die Namen warn_<feld>
    entsprechen den Feldern von modules.warnhub.config.HubConfig.
    """
    def _int(section, key, default, low, high):
        raw = (cfg.get(section, key, fallback='') or '').strip()
        try:
            return max(low, min(high, int(raw))) if raw else default
        except ValueError:
            return default

    def _ints(section, key):
        out = []
        for part in (cfg.get(section, key, fallback='') or '').replace(';', ',').split(','):
            if part.strip().isdigit():
                out.append(int(part.strip()))
        return out

    def _text(section, key, default=''):
        return (cfg.get(section, key, fallback=default) or '').strip()

    test_channel = _text('warnings', 'testChannel')
    # Eigener Ingest-Listener nur, wenn ein Port eingetragen ist. Ohne Port läuft
    # der Ingest über das Webportal ([webAdmin] port).
    own_port = _text('warnIngest', 'port')
    return {
        'warn_enabled': cfg.getboolean('warnings', 'enabled', fallback=False),
        'warn_db_path': _text('warnings', 'db', 'data/warnings.db') or 'data/warnings.db',
        'warn_mode': _text('warnings', 'mode', 'shadow').lower() or 'shadow',
        'warn_dispatcher': cfg.getboolean('warnings', 'dispatcher', fallback=True),
        'warn_channels': _ints('warnings', 'channels'),
        'warn_interface': _int('warnings', 'interface', 1, 1, 9),
        'warn_test_channel': int(test_channel) if test_channel.isdigit() else None,
        'warn_max_bytes': _int('warnings', 'maxBytes', 200, 60, 228),
        'warn_min_interval_s': _int('warnings', 'minIntervalSec', 60, 0, 86400),
        'warn_max_per_hour': _int('warnings', 'maxPerHour', 6, 0, 1000),
        'warn_gateway_auto_per_hour': _int('warnings', 'gatewayAutoPerHour', 10, 0, 1000),
        'warn_max_age_min': _int('warnings', 'maxAgeMin', 60, 1, 10080),
        'warn_region_file': _text('warnings', 'regionFile'),
        'warn_region_districts': [
            k.strip() for k in _text('warnings', 'regionDistricts').split(',') if k.strip()
        ],
        'warn_online_poll_min': _int('warnings', 'onlinePollMin', 10, 0, 1440),
        'warn_status_stale_s': _int('warnings', 'statusStaleSec', 180, 30, 86400),
        'warn_active_hold_min': _int('warnings', 'activeHoldMin', 120, 1, 10080),
        'warn_list_hours': _int('warnings', 'listHours', 12, 1, 720),
        'warn_duplicate_policy': _text('warnings', 'duplicatePolicy', 'hold').lower() or 'hold',
        'warn_allowed_aux_methods': [
            m.strip() for m in _text('warnings', 'allowedAuxMethods').split(',') if m.strip()
        ],
        'warn_multipart': cfg.getboolean('warnings', 'multipart', fallback=False),
        'warn_max_parts': _int('warnings', 'maxParts', 4, 1, 4),
        'warn_part_delay_s': _int('warnings', 'partDelaySec', 10, 0, 600),
        'warn_send_incomplete': cfg.getboolean('warnings', 'sendIncomplete', fallback=False),
        'warn_auto_partial': cfg.getboolean('warnings', 'autoPartial', fallback=False),
        'warn_auto_ensemble_scope': cfg.getboolean('warnings', 'autoEnsembleScope', fallback=False),
        'warn_retain_days': _int('warnings', 'retainDays', 365, 1, 3650),
        'warn_retain_irrelevant_days': _int('warnings', 'retainIrrelevantDays', 14, 1, 3650),
        'warn_retain_function_test_days': _int('warnings', 'retainFunctionTestDays', 2, 1, 3650),
        'warn_ingest_enabled': cfg.getboolean('warnIngest', 'enabled', fallback=True),
        'warn_host': _text('warnIngest', 'host', '127.0.0.1') or '127.0.0.1',
        'warn_via_portal': cfg.getboolean('warnIngest', 'portal', fallback=True),
        'warn_own_listener': own_port.isdigit() and int(own_port) > 0,
        'warn_port': min(int(own_port), 65535) if own_port.isdigit() and int(own_port) > 0 else 8443,
        'warn_tls_cert': _text('warnIngest', 'tlsCert'),
        'warn_tls_key': _text('warnIngest', 'tlsKey'),
        'warn_allow_insecure_http': cfg.getboolean('warnIngest', 'allowInsecureHttp', fallback=False),
        'warn_max_request_bytes': _int('warnIngest', 'maxRequestBytes', 262144, 16384, 16777216),
        'warn_rate_limit_per_min': _int('warnIngest', 'rateLimitPerMin', 600, 0, 100000),
        'warn_max_bytes_per_day': _int('warnIngest', 'maxBytesPerDay', 52428800, 0, 1099511627776),
    }


multiple_interface = False
if interface2_enabled or interface3_enabled or interface4_enabled or interface5_enabled or interface6_enabled or interface7_enabled or interface8_enabled or interface9_enabled:
    multiple_interface = True


def read_mqtt_listener_settings(cfg) -> dict:
    """[mqttListener] aus der Config lesen (Attributname → Wert).

    Bot-eigener, rein lesender MQTT-Zugang für Traceroutes im Lagebild. Leere Felder
    übernimmt der Mithörer vom Funk-Node (fromNode). Env überschreibt das Passwort.
    """
    port_raw = (cfg.get('mqttListener', 'port', fallback='') or '').strip()
    try:
        port = max(0, min(65535, int(port_raw))) if port_raw else 0
    except ValueError:
        port = 0
    return {
        'mqtt_listener_enabled': cfg.getboolean('mqttListener', 'enabled', fallback=False),
        'mqtt_listener_from_node': cfg.getboolean('mqttListener', 'fromNode', fallback=True),
        'mqtt_listener_host': (cfg.get('mqttListener', 'host', fallback='') or '').strip(),
        'mqtt_listener_port': port,
        'mqtt_listener_username': (cfg.get('mqttListener', 'username', fallback='') or '').strip(),
        'mqtt_listener_password': (
            os.environ.get('HESSENBOT_MQTT_LISTENER_PASSWORD', '')
            or (cfg.get('mqttListener', 'password', fallback='') or '')
        ),
        'mqtt_listener_tls': cfg.getboolean('mqttListener', 'tls', fallback=False),
        'mqtt_listener_root': (cfg.get('mqttListener', 'rootTopic', fallback='') or '').strip(),
        'mqtt_listener_client_id': (cfg.get('mqttListener', 'clientId', fallback='') or '').strip(),
        # unverschlüsselt hochgeladene Pakete (Gateway ohne MQTT-Verschlüsselung) auswerten
        'mqtt_listener_accept_plaintext': cfg.getboolean('mqttListener', 'acceptPlaintext', fallback=False),
    }


def read_antenna_settings(cfg) -> dict:
    """[antenna] aus der Config lesen (Attributname → Wert).

    Eigene Funktion, weil der ACP-Fallback ohne Modul-Reload (admin_web_ops) dieselben Werte
    braucht: Schlüssel wie ``enabled`` oder ``apiUrl`` sind nur zusammen mit der Sektion eindeutig.
    apiUrl/apiToken leer = nur lokal speichern. Env überschreibt die Config.
    """
    sync_min = cfg.getint('antenna', 'syncIntervalMin', fallback=5)
    sync_min = max(1, min(1440, sync_min))
    return {
        'antenna_enabled': cfg.getboolean('antenna', 'enabled', fallback=False),
        'antenna_db': (
            cfg.get('antenna', 'antenna_db', fallback='data/antenna.db') or 'data/antenna.db'
        ).strip() or 'data/antenna.db',
        'antenna_api_url': (
            os.environ.get('HESSENBOT_ANTENNA_API_URL', '').strip()
            or (cfg.get('antenna', 'apiUrl', fallback='') or '').strip()
        ).rstrip('/'),
        'antenna_api_token': (
            os.environ.get('HESSENBOT_ANTENNA_API_TOKEN', '').strip()
            or (cfg.get('antenna', 'apiToken', fallback='') or '').strip()
        ),
        'antenna_sync_interval_sec': sync_min * 60,
    }


# variables from the config.ini file
try:
    # general
    packet_dedup_enabled = config['general'].getboolean('packetDedupEnabled', True)
    packet_dedup_ttl_seconds = config['general'].getint('packetDedupTtlSeconds', 300)
    packet_dedup_max_entries = config['general'].getint('packetDedupMaxEntries', 8192)
    packet_dedup_hop_wait_ms = config['general'].getint('packetDedupHopWaitMs', 800)
    useDMForResponse = config['general'].getboolean('respond_by_dm_only', True)
    publicChannel = config['general'].getint('defaultChannel', 0) # the meshtastic public channel
    ignoreChannels = config['general'].get('ignoreChannels', '').split(',') # ignore these channels
    ignoreDefaultChannel = config['general'].getboolean('ignoreDefaultChannel', False)
    cmdBang = config['general'].getboolean('cmdBang', False) # default off
    # Channel "test" feature: reply in-channel (not DM) to a bare "test"/"Test"
    # on selected channels, bypassing the cmdBang "!" requirement.
    channel_test_enabled = config['channelTest'].getboolean('enabled', False)
    channel_test_channels = [
        c.strip() for c in config['channelTest'].get('channels', '').split(',') if c.strip()
    ]
    # Per channel: "1=long,2=react:👍,3=react" — missing entry defaults to long
    channel_test_modes = config['channelTest'].get('modes', '')
    explicitCmd = config['general'].getboolean('explicitCmd', True) # default on
    zuluTime = config['general'].getboolean('zuluTime', False) # aka 24 hour time
    log_messages_to_file = config['general'].getboolean('LogMessagesToFile', False) # default off
    # Template: log_backup_count · älterer Name: LogBackupCount
    # SectionProxy has no has_option — use membership or ConfigParser.has_option(section, key)
    if 'log_backup_count' in config['general']:
        log_backup_count = config['general'].getint('log_backup_count')
    else:
        log_backup_count = config['general'].getint('LogBackupCount', 32) # default 32 days
    syslog_to_file = config['general'].getboolean('SyslogToFile', True) # default on
    LOGGING_LEVEL = config['general'].get('sysloglevel', 'DEBUG') # default DEBUG
    urlTimeoutSeconds = config['general'].getint('urlTimeout', 15) # default 15 seconds for URL fetch timeout
    leaderboard_mesh_map_enabled = config['general'].getboolean('leaderboardMeshMapEnable', True)
    leaderboard_mesh_map_url = config['general'].get(
        'leaderboardMeshMapURL', 'https://map.meshhessen.de/nodes.json'
    ).strip()
    store_forward_enabled = config['general'].getboolean('StoreForward', True)
    storeFlimit = config['general'].getint('StoreLimit', 3) # default 3 messages for S&F
    reverseSF = config['general'].getboolean('reverseSF', False) # default False, send oldest first
    messages_channel = config['general'].getint('messagesChannel', 1)
    messages_limit = config['general'].getint('messagesLimit', 5)
    welcome_message = config['general'].get('welcome_message', WELCOME_MSG)
    welcome_message = (f"{welcome_message}").replace('\\n', '\n') # allow for newlines in the welcome message
    motd_enabled = config['general'].getboolean('motdEnabled', True)
    MOTD = config['general'].get('motd', MOTD)
    autoPingInChannel = config['general'].getboolean('autoPingInChannel', False)
    autoPingMax = max(1, config['general'].getint('autoPingMax', 10)) # höchstens so viele Auto-Pings je Anfrage
    enableCmdHistory = config['general'].getboolean('enableCmdHistory', True)
    # Template: lheardCmdIgnoreNodes · älterer Name: lheardCmdIgnoreNode
    _lheard_ignore = config['general'].get(
        'lheardCmdIgnoreNodes',
        config['general'].get('lheardCmdIgnoreNode', ''),
    )
    lheardCmdIgnoreNode = _lheard_ignore.split(',')
    whoami_enabled = config['general'].getboolean('whoami', True)
    bee_enabled = config['general'].getboolean('bee', False) # 🐝 off by default undocumented
    solar_conditions_enabled = config['general'].getboolean('spaceWeather', True)
    wikipedia_enabled = config['general'].getboolean('wikipedia', False)
    use_kiwix_server = config['general'].getboolean('useKiwixServer', False)
    kiwix_url = config['general'].get('kiwixURL', 'http://127.0.0.1:8080')
    kiwix_library_name = config['general'].get('kiwixLibraryName', 'wikipedia_en_100_nopic_2024-06')
    llm_enabled = config['general'].getboolean('ollama', False) # https://ollama.com
    ollamaHostName = config['general'].get('ollamaHostName', 'http://localhost:11434') # default localhost
    llmModel = config['general'].get('ollamaModel', 'gemma3:270m') # default gemma3:270m
    rawLLMQuery = config['general'].getboolean('rawLLMQuery', True) #default True
    llmReplyToNonCommands = config['general'].getboolean('llmReplyToNonCommands', True) # default True
    llmUseWikiContext = config['general'].getboolean('llmUseWikiContext', False) # default False
    useOpenWebUI = config['general'].getboolean('useOpenWebUI', False) # default False
    openWebUIURL = config['general'].get('openWebUIURL', 'http://localhost:3000') # default localhost:3000
    openWebUIAPIKey = config['general'].get('openWebUIAPIKey', '') # default empty
    dont_retry_disconnect = config['general'].getboolean('dont_retry_disconnect', False) # default False, retry on disconnect
    favoriteNodeList = config['general'].get('favoriteNodeList', '').split(',')
    enableEcho = config['general'].getboolean('enableEcho', False) # default False
    echoChannel = config['general'].getint('echoChannel', '9') # default 9, empty string to ignore
    rssEnable = config['general'].getboolean('rssEnable', True) # default True
    rssFeedURL = config['general'].get('rssFeedURL', 'http://www.hackaday.com/rss.xml,https://www.arrl.org/rss/arrl.rss').split(',')
    rssMaxItems = config['general'].getint('rssMaxItems', 3) # default 3 items
    rssTruncate = config['general'].getint('rssTruncate', 100) # default 100 characters
    rssFeedNames = config['general'].get('rssFeedNames', 'default,arrl').split(',')
    newsAPI_KEY = config['general'].get('newsAPI_KEY', '') # default empty
    newsAPIregion = config['general'].get('newsAPIregion', 'us') # default us
    enable_headlines = config['general'].getboolean('enableNewsAPI', False) # default False
    newsAPIsort = config['general'].get('sort_by', 'relevancy') # default publishedAt

    # sentry
    sentry_enabled = config['sentry'].getboolean('SentryEnabled', False) # default False
    secure_channel = config['sentry'].getint('SentryChannel', 2) # default 2
    secure_interface = config['sentry'].getint('SentryInterface', 1) # default 1
    sentry_holdoff = config['sentry'].getint('SentryHoldoff', 9) # default 9
    sentryIgnoreList = config['sentry'].get('sentryIgnoreList', '').split(',')
    sentryWatchList = config['sentry'].get('sentryWatchList', '').split(',')
    sentry_radius = config['sentry'].getint('SentryRadius', 100) # default 100 meters
    email_sentry_alerts = config['sentry'].getboolean('emailSentryAlerts', False) # default False
    highfly_enabled = config['sentry'].getboolean('highFlyingAlert', True) # default True
    highfly_altitude = config['sentry'].getint('highFlyingAlertAltitude', 2000) # default 2000 meters
    highfly_channel = config['sentry'].getint('highFlyingAlertChannel', 2) # default 2
    highfly_interface = config['sentry'].getint('highFlyingAlertInterface', 1) # default 1
    highfly_ignoreList = config['sentry'].get('highFlyingIgnoreList', '').split(',') # default empty
    highfly_check_openskynetwork = config['sentry'].getboolean('highflyOpenskynetwork', True) # default True check with OpenSkyNetwork if highfly detected
    detctionSensorAlert = config['sentry'].getboolean('detectionSensorAlert', False) # default False
    reqLocationEnabled = config['sentry'].getboolean('reqLocationEnabled', False) # default False
    cmdShellSentryAlerts = config['sentry'].getboolean('cmdShellSentryAlerts', False) # default False
    sentryAlertNear = config['sentry'].get('sentryAlertNear', 'sentry_alert_near.sh') # default sentry_alert_near.sh
    # Template: sentryAlertAway · älterer Name: sentryAlertFar
    sentryAlertFar = config['sentry'].get(
        'sentryAlertAway',
        config['sentry'].get('sentryAlertFar', 'sentry_alert_far.sh'),
    )

    # location
    location_enabled = config['location'].getboolean('enabled', True)
    latitudeValue = config['location'].getfloat('lat', 48.50)
    longitudeValue = config['location'].getfloat('lon', -123.0)
    fuzz_config_location = config['location'].getboolean('fuzzConfigLocation', True) # default True
    # Template: fuzzItAll · älterer Name: fuzzAllLocations
    if 'fuzzItAll' in config['location']:
        fuzzItAll = config['location'].getboolean('fuzzItAll')
    else:
        fuzzItAll = config['location'].getboolean('fuzzAllLocations', False)
    use_meteo_wxApi = config['location'].getboolean('UseMeteoWxAPI', False) # default False use NOAA
    metar_enabled = config['location'].getboolean('metar_enabled', True)
    wx_extra_commands = config['location'].getboolean('wxExtraCommands', True)
    blitz_live_data = config['location'].getboolean('blitzLiveData', True)
    blitz_radius_km = config['location'].getint('blitzRadiusKm', 150)
    blitzortung_user = config['location'].get('blitzortungUser', '').strip()
    blitzortung_password = config['location'].get('blitzortungPassword', '').strip()
    # Automatic lightning proximity alerts (!blitzwatch)
    blitz_watch_enabled = config['location'].getboolean('blitzWatchEnabled', True)
    blitz_watch_default_radius_km = config['location'].getint('blitzWatchDefaultRadiusKm', 8)
    blitz_watch_max_radius_km = config['location'].getint('blitzWatchMaxRadiusKm', 10)
    blitz_watch_cooldown_sec = config['location'].getint('blitzWatchCooldownMin', 60) * 60
    blitz_watch_poll_sec = config['location'].getint('blitzWatchPollMin', 5) * 60
    _bw_ch = config['location'].get('blitzWatchChannel', '').strip()
    blitz_watch_channel = int(_bw_ch) if _bw_ch.isdigit() else None
    blitzwatch_db = config['location'].get('blitzwatch_db', 'data/blitzwatch.db')
    use_metric = config['location'].getboolean('useMetric', False) # default Imperial units
    location_request_enabled = config['location'].getboolean('locationRequestEnabled', True)
    location_request_timeout_sec = config['location'].getint('locationRequestTimeoutSec', 25)
    location_request_cooldown_sec = config['location'].getint('locationRequestCooldownSec', 60)
    repeater_lookup = config['location'].get('repeaterLookup', 'rbook') # default repeater lookup source
    n2yoAPIKey = config['location'].get('n2yoAPIKey', '') # default empty
    satListConfig = config['location'].get('satList', '25544').split(',') # default 25544 ISS
    riverListDefault = config['location'].get('riverList', '').split(',') # default None
    coastalEnabled = config['location'].getboolean('coastalEnabled', False) # default False
    myCoastalZone = config['location'].get('myCoastalZone', None) # default None
    coastalForecastDays = config['location'].getint('coastalForecastDays', 3) # default 3 days

    # location alerts
    alert_duration = config['location'].getint('alertDuration', 20) # default 20 minutes
    if alert_duration < 10: # the API calls need throttle time
        alert_duration = 10
    eAlertBroadcastEnabled = config['location'].getboolean('eAlertBroadcastEnabled', False) # old deprecated name
    ipawsAlertEnabled = config['location'].getboolean('ipawsAlertEnabled', False) # default False new ^
    # Keep both in sync for backward compatibility
    if eAlertBroadcastEnabled or ipawsAlertEnabled:
        eAlertBroadcastEnabled = True
        ipawsAlertEnabled = True
    wxAlertBroadcastEnabled = config['location'].getboolean('wxAlertBroadcastEnabled', False) # default False
    volcanoAlertBroadcastEnabled = config['location'].getboolean('volcanoAlertBroadcastEnabled', False) # default False
    enableGBalerts = config['location'].getboolean('enableGBalerts', False) # default False
    enableDEalerts = config['location'].getboolean('enableDEalerts', False) # default False
    deAlertAutoBroadcast = config['location'].getboolean('deAlertAutoBroadcast', False)

    ignoreEASenable = config['location'].getboolean('ignoreEASenable', False) # default False
    ignoreEASwords = config['location'].get('ignoreEASwords', 'test,advisory').split(',') # default test,advisory
    ignoreFEMAenable = config['location'].getboolean('ignoreFEMAenable', True) # default True
    ignoreFEMAwords = config['location'].get('ignoreFEMAwords', 'test,exercise').split(',') # default test,exercise
    ignoreUSGSEnable = config['location'].getboolean('ignoreVolcanoEnable', False) # default False
    ignoreUSGSWords = config['location'].get('ignoreVolcanoWords', 'test,advisory').split(',') # default test,advisory
    
    forecastDuration = config['location'].getint('NOAAforecastDuration', 4) # NOAA forcast days
    numWxAlerts = config['location'].getint('NOAAalertCount', 2) # default 2 alerts
    enableExtraLocationWx = config['location'].getboolean('enableExtraLocationWx', False) # default False
    myStateFIPSList = config['location'].get('myFIPSList', '').split(',') # default empty
    mySAMEList = config['location'].get('mySAMEList', '').split(',') # default empty
    myRegionalKeysDE = config['location'].get('myRegionalKeysDE', '110000000000').split(',') # default city Berlin
    eAlertBroadcastChannel = config['location'].get('eAlertBroadcastCh', '').split(',') # default empty

    # any US alerts enabled
    usAlerts = (
        ipawsAlertEnabled or
        wxAlertBroadcastEnabled or
        volcanoAlertBroadcastEnabled or
        eAlertBroadcastEnabled
        )
    
    # emergency response
    emergency_responder_enabled = config['emergencyHandler'].getboolean('enabled', False)
    emergency_responder_alert_channel = config['emergencyHandler'].getint('alert_channel', 2) # default 2
    emergency_responder_alert_interface = config['emergencyHandler'].getint('alert_interface', 1) # default 1
    emergency_responder_email = config['emergencyHandler'].get('email', '').split(',')


    # bbs
    bbs_enabled = config['bbs'].getboolean('enabled', False)
    bbsdb = config['bbs'].get('bbsdb', 'data/bbsdb.pkl')
    bbs_ban_list = config['bbs'].get('bbs_ban_list', '').split(',')
    bbs_admin_list = config['bbs'].get('bbs_admin_list', '').split(',')
    # Admin-Befehle aus dem Mesh nur per PKI-verschlüsselter DM (Absendernummern sind fälschbar)
    bbs_admin_require_pki = config['bbs'].getboolean('adminRequirePki', True)
    bbs_link_enabled = config['bbs'].getboolean('bbslink_enabled', False)
    bbs_link_whitelist = config['bbs'].get('bbslink_whitelist', '').split(',')
    bbsAPI_enabled = config['bbs'].getboolean('bbsAPI_enabled', False)
    bbs_dm_user_ack_enabled = config['bbs'].getboolean('bbsDmUserAckEnabled', False)
    bbs_dm_ack_retry_seconds = config['bbs'].getint('bbsDmAckRetrySeconds', 900)
    bbs_dm_ack_max_attempts = config['bbs'].getint('bbsDmAckMaxAttempts', 5)
    bbs_dm_ack_expire_seconds = config['bbs'].getint('bbsDmAckExpireSeconds', 7200)
    bbs_dm_notify_sender = config['bbs'].getboolean('bbsDmNotifySender', True)
    bbs_group_dm_max_recipients = config['bbs'].getint('bbsGroupDmMaxRecipients', 20)
    bbs_group_dm_send_gap_seconds = config['bbs'].getint('bbsGroupDmSendGapSeconds', 5)
    bbs_dm_queue_max_days = max(0, config['bbs'].getint('dmQueueMaxDays', 0)) # 0 = nie zugestellte Post nie löschen

    # Umfragen
    polls_enabled = config['polls'].getboolean('enabled', True)
    polls_max_options = config['polls'].getint('max_options', 8)
    polls_allow_revote = config['polls'].getboolean('allow_revote', True)
    
    # checklist
    checklist_enabled = config['checklist'].getboolean('enabled', False)
    checklist_db = config['checklist'].get('checklist_db', 'data/checklist.db')
    reverse_in_out = config['checklist'].getboolean('reverse_in_out', False)
    checklist_auto_approve = config['checklist'].getboolean('auto_approve', True) # default True

    # qrz hello
    qrz_hello_enabled = config['qrz'].getboolean('enabled', False)
    qrz_db = config['qrz'].get('qrz_db', 'data/qrz.db')
    qrz_hello_string = config['qrz'].get('qrz_hello_string', 'Hessenbot (Meshhessen) — DM für mehr Infos.')
    train_qrz = config['qrz'].getboolean('training', True)
    
    # inventory and POS
    inventory_enabled = config['inventory'].getboolean('enabled', False)
    inventory_db = config['inventory'].get('inventory_db', 'data/inventory.db')
    disable_penny = config['inventory'].getboolean('disable_penny', False)
    
    # location mapping
    locations_db = config['location'].get('locations_db', 'data/locations.db')
    public_location_admin_manage = config['location'].getboolean('public_location_admin_manage', False)
    delete_public_locations_admins_only = config['location'].getboolean('delete_public_locations_admins_only', False)
    
    # E-Mail Settings
    sysopEmails = config['smtp'].get('sysopEmails', '').split(',')
    enableSMTP = config['smtp'].getboolean('enableSMTP', False)
    enableImap = config['smtp'].getboolean('enableImap', False)
    SMTP_SERVER = config['smtp'].get('SMTP_SERVER', 'smtp.gmail.com')
    SMTP_PORT = config['smtp'].getint('SMTP_PORT', 587)
    FROM_EMAIL = config['smtp'].get('FROM_EMAIL', 'none@gmail.com')
    SMTP_AUTH = config['smtp'].getboolean('SMTP_AUTH', True)
    SMTP_USERNAME = config['smtp'].get('SMTP_USERNAME', FROM_EMAIL)
    SMTP_PASSWORD = config['smtp'].get('SMTP_PASSWORD', 'password')
    EMAIL_SUBJECT = config['smtp'].get('EMAIL_SUBJECT', 'Meshtastic✉️')
    IMAP_SERVER = config['smtp'].get('IMAP_SERVER', 'imap.gmail.com')
    IMAP_PORT = config['smtp'].getint('IMAP_PORT', 993)
    IMAP_USERNAME = config['smtp'].get('IMAP_USERNAME', SMTP_USERNAME)
    IMAP_PASSWORD = config['smtp'].get('IMAP_PASSWORD', SMTP_PASSWORD)
    IMAP_FOLDER = config['smtp'].get('IMAP_FOLDER', 'inbox')
    # Tageslimits für Mails, die Mesh-Nutzer auslösen (email:/sms:); 0 = kein Limit
    smtp_max_per_node_per_day = max(0, config['smtp'].getint('maxMailsPerNodePerDay', 10))
    smtp_max_per_day = max(0, config['smtp'].getint('maxMailsPerDay', 50))

    # repeater
    repeater_enabled = config['repeater'].getboolean('enabled', False)
    repeater_channels = config['repeater'].get('repeater_channels', '').split(',')

    # scheduler
    scheduler_enabled = config['scheduler'].getboolean('enabled', False)
    schedulerInterface = config['scheduler'].getint('interface', 1) # default interface 1
    schedulerChannel = config['scheduler'].getint('channel', 2) # default channel 2
    schedulerMessage = config['scheduler'].get('message', 'Scheduled message') # default message
    schedulerInterval = config['scheduler'].get('interval', '') # default empty
    schedulerTime = config['scheduler'].get('time', '') # default empty
    schedulerValue = config['scheduler'].get('value', '') # default empty
    schedulerMotd = config['scheduler'].getboolean('schedulerMotd', False) # default False

    # MOTD / News automatic broadcast (Web-Admin; independent of [scheduler])
    motd_broadcast_enabled = config['motdBroadcast'].getboolean('enabled', False)
    motd_broadcast_interface = config['motdBroadcast'].getint('interface', 1)
    motd_broadcast_channel = config['motdBroadcast'].getint('channel', 2)
    motd_broadcast_mode = config['motdBroadcast'].get('mode', 'day').strip().lower()
    motd_broadcast_interval = config['motdBroadcast'].get('interval', '1').strip()
    motd_broadcast_time = config['motdBroadcast'].get('time', '09:00').strip()

    news_broadcast_enabled = config['newsBroadcast'].getboolean('enabled', False)
    news_broadcast_interface = config['newsBroadcast'].getint('interface', 1)
    news_broadcast_channel = config['newsBroadcast'].getint('channel', 2)
    news_broadcast_mode = config['newsBroadcast'].get('mode', 'hour').strip().lower()
    news_broadcast_interval = config['newsBroadcast'].get('interval', '6').strip()
    news_broadcast_time = config['newsBroadcast'].get('time', '').strip()

    # radio monitoring
    radio_detection_enabled = config['radioMon'].getboolean('enabled', False)
    dxspotter_enabled = config['radioMon'].getboolean('dxspotter_enabled', True) # default True
    rigControlServerAddress = config['radioMon'].get('rigControlServerAddress', 'localhost:4532') # default localhost:4532
    sigWatchBroadcastCh = config['radioMon'].get('sigWatchBroadcastCh', '2').split(',') # default Channel 2
    sigWatchBroadcastInterface = config['radioMon'].getint('sigWatchBroadcastInterface', 1) # default interface 1
    signalDetectionThreshold = config['radioMon'].getint('signalDetectionThreshold', -10) # default -10 dBm
    signalHoldTime = config['radioMon'].getint('signalHoldTime', 10) # default 10 seconds
    signalCooldown = config['radioMon'].getint('signalCooldown', 5) # default 1 second
    signalCycleLimit = config['radioMon'].getint('signalCycleLimit', 5) # default 5 cycles, used with SIGNAL_COOLDOWN
    voxDetectionEnabled = config['radioMon'].getboolean('voxDetectionEnabled', False) # default VOX detection disabled
    voxDescription = config['radioMon'].get('voxDescription', 'VOX') # default VOX detected audio message
    useLocalVoxModel = config['radioMon'].getboolean('useLocalVoxModel', False) # default False
    localVoxModelPath = config['radioMon'].get('localVoxModelPath', 'no') # default models/vox.tflite
    voxLanguage = config['radioMon'].get('voxLanguage', 'en-US') # default en-US
    voxInputDevice = config['radioMon'].get('voxInputDevice', 'default') # default default
    voxOnTrapList = config['radioMon'].getboolean('voxOnTrapList', False) # default False
    voxTrapList = config['radioMon'].get('voxTrapList', 'chirpy').split(',') # default chirpy
    voxEnableCmd = config['radioMon'].getboolean('voxEnableCmd', True) # default True
    meshagesTTS = config['radioMon'].getboolean('meshagesTTS', False) # default False
    ttsChannels = config['radioMon'].get('ttsChannels', '2').split(',') # default Channel 2
    ttsnoWelcome = config['radioMon'].getboolean('ttsnoWelcome', False) # default False
    
    # WSJT-X and JS8Call monitoring
    wsjtx_detection_enabled = config['radioMon'].getboolean('wsjtxDetectionEnabled', False) # default WSJT-X detection disabled
    wsjtx_udp_server_address = config['radioMon'].get('wsjtxUdpServerAddress', '127.0.0.1:2237') # default localhost:2237
    wsjtx_watched_callsigns = config['radioMon'].get('wsjtxWatchedCallsigns', '') # default empty (all callsigns)
    js8call_detection_enabled = config['radioMon'].getboolean('js8callDetectionEnabled', False) # default JS8Call detection disabled
    js8call_server_address = config['radioMon'].get('js8callServerAddress', '127.0.0.1:2442') # default localhost:2442
    js8call_watched_callsigns = config['radioMon'].get('js8callWatchedCallsigns', '') # default empty (all callsigns)

    # file monitor
    file_monitor_enabled = config['fileMon'].getboolean('filemon_enabled', False)
    file_monitor_file_path = config['fileMon'].get('file_path', 'alert.txt') # default alert.txt
    file_monitor_broadcastCh = config['fileMon'].get('broadcastCh', '2').split(',') # default Channel 2
    read_news_enabled = config['fileMon'].getboolean('enable_read_news', False) # default disabled
    news_file_path = config['fileMon'].get('news_file_path', '../data/news.txt') # default ../data/news.txt
    news_random_line_only = config['fileMon'].getboolean('news_random_line', False) # default False
    news_block_mode = config['fileMon'].getboolean('news_block_mode', False) # default False
    if news_random_line_only and news_block_mode:
        news_random_line_only = False
    enable_runShellCmd = config['fileMon'].getboolean('enable_runShellCmd', False) # default False
    allowXcmd = config['fileMon'].getboolean('allowXcmd', False) # default False
    xCmd2factorEnabled = config['fileMon'].getboolean('twoFactor_enabled', True) # default True
    xCmd2factor_timeout = config['fileMon'].getint('twoFactor_timeout', 100) # default 100 seconds

    # web admin (Flask UI: alert/news edit, log browser; optional HESSENBOT_WEB_PASSWORD / HESSENBOT_WEB_SECRET)
    web_admin_enabled = config['webAdmin'].getboolean('enabled', False)
    web_admin_host = config['webAdmin'].get('host', '127.0.0.1')
    web_admin_port = config['webAdmin'].getint('port', 5000)
    web_admin_secret_key = os.environ.get('HESSENBOT_WEB_SECRET', config['webAdmin'].get('secret_key', ''))
    web_admin_username = config['webAdmin'].get('username', 'admin')
    web_admin_password = os.environ.get('HESSENBOT_WEB_PASSWORD', config['webAdmin'].get('password', ''))
    web_admin_users_db = config['webAdmin'].get('users_db', 'data/web_admin_users.db').strip() or 'data/web_admin_users.db'
    web_admin_alert_file = config['webAdmin'].get('alert_file', '').strip()
    web_admin_news_file = config['webAdmin'].get('news_file', '').strip()
    web_admin_log_dir = config['webAdmin'].get('log_dir', '').strip()
    web_admin_public_url = config['webAdmin'].get('publicUrl', '').strip()
    web_admin_host_net_check_target = (
        config['webAdmin'].get('hostNetCheckTarget', '1.1.1.1:443').strip() or '1.1.1.1:443'
    )
    web_admin_trust_cloudflare_headers = config['webAdmin'].getboolean(
        'trustCloudflareHeaders', True
    )
    web_admin_security_headers = config['webAdmin'].getboolean('securityHeaders', True)
    web_admin_auth_fail_log = config['webAdmin'].getboolean('authFailLog', True)
    # Service-API: Schalter + SHA-256-Hash (Klartext nur einmal im Admin-Tab „API“).
    # Env HESSENBOT_API_TOKEN (Klartext) überschreibt den Config-Hash zur Laufzeit.
    web_admin_api_enabled = config['webAdmin'].getboolean('api_enabled', False)
    web_admin_api_token_hash = config['webAdmin'].get('api_token_hash', '').strip().lower()
    web_admin_api_token = os.environ.get('HESSENBOT_API_TOKEN', '').strip()  # nur Env; Config-Klartext ist deprecated
    web_admin_impressum_operator = config['webAdmin'].get('impressumOperator', '').strip()
    web_admin_impressum_address = config['webAdmin'].get('impressumAddress', '').strip()
    web_admin_impressum_email = config['webAdmin'].get('impressumEmail', '').strip()
    web_admin_impressum_phone = config['webAdmin'].get('impressumPhone', '').strip()
    web_admin_impressum_extra = config['webAdmin'].get('impressumExtra', '').strip()
    web_admin_datenschutz_extra = config['webAdmin'].get('datenschutzExtra', '').strip()

    # messaging settings
    responseDelay = config['messagingSettings'].getfloat('responseDelay', 0.7) # default 0.7
    splitDelay = config['messagingSettings'].getfloat('splitDelay', 0) # default 0
    MESSAGE_CHUNK_SIZE = config['messagingSettings'].getint('MESSAGE_CHUNK_SIZE', 160) # default 160 chars
    wantAck = config['messagingSettings'].getboolean('wantAck', False) # default False
    wantAckOnDm = config['messagingSettings'].getboolean('wantAckOnDm', True) # default True — first DM chunk only
    dm_delivery_fail_alert_threshold = config['messagingSettings'].getint('dmDeliveryFailAlertThreshold', 3)
    maxBuffer = config['messagingSettings'].getint('maxBuffer', 200) # default 200 bytes
    maxReplyChunks = max(0, config['messagingSettings'].getint('maxReplyChunks', 6)) # Teile je Befehlsantwort, 0 = aus
    maxReplyPacketsPerMin = max(0, config['messagingSettings'].getint('maxReplyPacketsPerMin', 40)) # Antwortpakete/min gesamt, 0 = aus
    enableHopLogs = config['messagingSettings'].getboolean('enableHopLogs', False) # default False
    mqtt_hop_fallbacks = config['messagingSettings'].getboolean('mqttHopFallbacks', True) # tunneled RX only
    # Admin LoRa packetrate: poll own-node LocalStats over the API (no LoRa); 0 = off
    local_stats_poll_sec = config['messagingSettings'].getint('localStatsPollSec', 60)
    debugMetadata = config['messagingSettings'].getboolean('debugMetadata', False) # default False
    metadataFilter = config['messagingSettings'].get('metadataFilter', '').split(',') # default empty
    DEBUGpacket = config['messagingSettings'].getboolean('DEBUGpacket', False) # default False
    noisyNodeLogging = config['messagingSettings'].getboolean('noisyNodeLogging', False) # default False
    logMetaStats = config['messagingSettings'].getboolean('logMetaStats', True) # default True
    logSimulatorPackets = config['messagingSettings'].getboolean('logSimulatorPackets', False) # default False (noisy on MQTT/sim meshes)
    noisyTelemetryLimit = config['messagingSettings'].getint('noisyTelemetryLimit', 5) # default 5 packets
    autoBanEnabled = config['messagingSettings'].getboolean('autoBanEnabled', False) # default False
    autoBanThreshold = config['messagingSettings'].getint('autoBanThreshold', 5) # default 5 offenses
    autoBanTimeframe = config['messagingSettings'].getint('autoBanTimeframe', 3600) # default 1 hour in seconds
    apiThrottleValue = config['messagingSettings'].getint('apiThrottleValue', 20) # default 20 requests
    cmdRateLimitEnabled = config['messagingSettings'].getboolean('cmdRateLimitEnabled', True)
    cmdRateLimitMax = config['messagingSettings'].getint('cmdRateLimitMax', 3) # max commands per window
    cmdRateLimitWindow = config['messagingSettings'].getint('cmdRateLimitWindow', 60) # window in seconds
    cmdRateLimitNotifyOnce = config['messagingSettings'].getboolean('cmdRateLimitNotifyOnce', True)
    cmdExpensiveCooldownSec = config['messagingSettings'].getint('cmdExpensiveCooldownSec', 45)
    _exp_cmds = config['messagingSettings'].get(
        'cmdExpensiveCommands',
        'wx,wxc,warning,dealert,blitz,uv,regen,trace,whereami,rlist,satpass,tide,river,earthquake',
    )
    cmdExpensiveCommands = [
        c.strip().lower().rstrip('?') for c in str(_exp_cmds).split(',') if c.strip()
    ]

    # data persistence settings
    dataPersistence_enabled = config.getboolean('dataPersistence', 'enabled', fallback=True) # default True
    dataPersistence_interval = config.getint('dataPersistence', 'interval', fallback=300) # default 300 seconds (5 minutes)

    # Shared mesh observation / telemetry SQLite store (Lagebild + ingest).
    # Default enabled=False: no DB file / no RX ingest (no silent behaviour change).
    mesh_store_enabled = config.getboolean('meshStore', 'enabled', fallback=False)
    mesh_store_db = (
        config.get('meshStore', 'db', fallback='data/mesh_store.db') or 'data/mesh_store.db'
    ).strip()
    mesh_store_max_mb = config.getint('meshStore', 'maxMb', fallback=512)
    if mesh_store_max_mb < 16:
        mesh_store_max_mb = 16
    if mesh_store_max_mb > 32768:
        mesh_store_max_mb = 32768
    mesh_store_packet_retain_days = config.getint('meshStore', 'packetRetainDays', fallback=30)
    if mesh_store_packet_retain_days < 1:
        mesh_store_packet_retain_days = 1
    if mesh_store_packet_retain_days > 3650:
        mesh_store_packet_retain_days = 3650
    mesh_store_telemetry_retain_days = config.getint(
        'meshStore', 'telemetryRetainDays', fallback=90
    )
    if mesh_store_telemetry_retain_days < 1:
        mesh_store_telemetry_retain_days = 1
    if mesh_store_telemetry_retain_days > 3650:
        mesh_store_telemetry_retain_days = 3650
    mesh_store_telemetry_raw_retain_hours = config.getint(
        'meshStore', 'telemetryRawRetainHours', fallback=72
    )
    if mesh_store_telemetry_raw_retain_hours < 1:
        mesh_store_telemetry_raw_retain_hours = 1
    if mesh_store_telemetry_raw_retain_hours > 87600:
        mesh_store_telemetry_raw_retain_hours = 87600
    mesh_store_retention_interval_seconds = config.getint(
        'meshStore', 'retentionIntervalSeconds', fallback=3600
    )
    if mesh_store_retention_interval_seconds < 60:
        mesh_store_retention_interval_seconds = 60
    if mesh_store_retention_interval_seconds > 604800:
        mesh_store_retention_interval_seconds = 604800
    mesh_store_node_retain_days = config.getint('meshStore', 'nodeRetainDays', fallback=30)
    if mesh_store_node_retain_days < 1:
        mesh_store_node_retain_days = 1
    if mesh_store_node_retain_days > 3650:
        mesh_store_node_retain_days = 3650

    # Public Lagebild radar (UI). Default access=public — no silent lock-down.
    lagebild_enabled = config.getboolean('lagebild', 'enabled', fallback=True)
    lagebild_access = (
        config.get('lagebild', 'access', fallback='public') or 'public'
    ).strip().lower()
    if lagebild_access not in ('public', 'users'):
        lagebild_access = 'public'
    lagebild_radius_km = config.getint('lagebild', 'radiusKm', fallback=135)
    if lagebild_radius_km < 30:
        lagebild_radius_km = 30
    if lagebild_radius_km > 180:
        lagebild_radius_km = 180
    # View center of the radar. Default = centre of Hessen so the whole state
    # fills the scope; the bot is drawn at its real position (tower marker).
    # viewCenter = region | bot
    lagebild_view_center = (
        config.get('lagebild', 'viewCenter', fallback='region') or 'region'
    ).strip().lower()
    if lagebild_view_center not in ('region', 'bot'):
        lagebild_view_center = 'region'
    lagebild_view_lat = config.getfloat('lagebild', 'viewLat', fallback=50.53)
    lagebild_view_lon = config.getfloat('lagebild', 'viewLon', fallback=9.15)
    if not (-90.0 <= lagebild_view_lat <= 90.0):
        lagebild_view_lat = 50.53
    if not (-180.0 <= lagebild_view_lon <= 180.0):
        lagebild_view_lon = 9.15
    # Empty light/dark URLs = radar only (no silent default upstream). Env overrides.
    # Legacy tileUrl (pre light/dark split) feeds light only when tileUrlLight is empty.
    _legacy_tile_url = (config.get('lagebild', 'tileUrl', fallback='') or '').strip()
    lagebild_tile_url_light = (
        os.environ.get('HESSENBOT_TILE_URL_LIGHT', '').strip()
        or (config.get('lagebild', 'tileUrlLight', fallback='') or '').strip()
        or _legacy_tile_url
    )
    lagebild_tile_url_dark = (
        os.environ.get('HESSENBOT_TILE_URL_DARK', '').strip()
        or (config.get('lagebild', 'tileUrlDark', fallback='') or '').strip()
    )
    # Empty → runtime default "hessenbot-v1.0". Env HESSENBOT_TILE_USER_AGENT overrides.
    lagebild_tile_user_agent = (
        os.environ.get('HESSENBOT_TILE_USER_AGENT', '').strip()
        or (config.get('lagebild', 'tileUserAgent', fallback='') or '').strip()
    )
    lagebild_vector_style_osm = (
        os.environ.get('HESSENBOT_VECTOR_STYLE_OSM', '').strip()
        or (config.get('lagebild', 'vectorStyleOsm', fallback='') or '').strip()
    )
    lagebild_vector_style_dark = (
        os.environ.get('HESSENBOT_VECTOR_STYLE_DARK', '').strip()
        or (config.get('lagebild', 'vectorStyleDark', fallback='') or '').strip()
    )
    lagebild_tile_attribution = (
        config.get('lagebild', 'tileAttribution', fallback='') or ''
    ).strip()
    lagebild_tile_cache_mb = config.getint('lagebild', 'tileCacheMb', fallback=100)
    if lagebild_tile_cache_mb < 16:
        lagebild_tile_cache_mb = 16
    if lagebild_tile_cache_mb > 512:
        lagebild_tile_cache_mb = 512
    lagebild_tile_cache_dir = (
        config.get('lagebild', 'tileCacheDir', fallback='data/maptiles') or 'data/maptiles'
    ).strip() or 'data/maptiles'
    lagebild_map_opacity_default = config.getint(
        'lagebild', 'mapOpacityDefault', fallback=45
    )
    if lagebild_map_opacity_default < 0:
        lagebild_map_opacity_default = 0
    if lagebild_map_opacity_default > 100:
        lagebild_map_opacity_default = 100

    # Antennenpflege (ant / Portal /antenne) + Übertragung an den Meshhessen-MQTT-Webadmin.
    _antenna_cfg = read_antenna_settings(config)
    antenna_enabled = _antenna_cfg['antenna_enabled']
    antenna_db = _antenna_cfg['antenna_db']
    antenna_api_url = _antenna_cfg['antenna_api_url']
    antenna_api_token = _antenna_cfg['antenna_api_token']
    antenna_sync_interval_sec = _antenna_cfg['antenna_sync_interval_sec']

    # MQTT-Mithörer fürs Lagebild (eigener lesender Broker-Zugang des Bots, nur Traceroutes).
    _mqtt_listener_cfg = read_mqtt_listener_settings(config)
    mqtt_listener_enabled = _mqtt_listener_cfg['mqtt_listener_enabled']
    mqtt_listener_from_node = _mqtt_listener_cfg['mqtt_listener_from_node']
    mqtt_listener_host = _mqtt_listener_cfg['mqtt_listener_host']
    mqtt_listener_port = _mqtt_listener_cfg['mqtt_listener_port']
    mqtt_listener_username = _mqtt_listener_cfg['mqtt_listener_username']
    mqtt_listener_password = _mqtt_listener_cfg['mqtt_listener_password']
    mqtt_listener_tls = _mqtt_listener_cfg['mqtt_listener_tls']
    mqtt_listener_root = _mqtt_listener_cfg['mqtt_listener_root']
    mqtt_listener_client_id = _mqtt_listener_cfg['mqtt_listener_client_id']
    mqtt_listener_accept_plaintext = _mqtt_listener_cfg['mqtt_listener_accept_plaintext']

    # Warnspeicher für externe Warnquellen (DAB+-Gateways): [warnings] und [warnIngest].
    # Legt die Attribute warn_* an (siehe read_warning_settings).
    _warn_cfg = read_warning_settings(config)
    globals().update(_warn_cfg)
    warn_enabled = _warn_cfg['warn_enabled']
except Exception as e:
    print(f"System: Error reading config file: {e}")
    print("System: Check the config.ini against config.template file for missing sections or values.")
    print("System: Exiting...")
    exit(1)


CHANNEL_TEST_DEFAULT_EMOJI = "📡"
CHANNEL_TEST_DEFAULT_MQTT_EMOJI = "☁️"
CHANNEL_TEST_EMOJI_CHOICES = ("📡", "☁️", "👍", "✅", "🌐", "🛜", "📶")
CHANNEL_TEST_MQTT_TOKEN = "mqtt="


def _channel_test_pick(emoji: str, default: str) -> str:
    return emoji if emoji in CHANNEL_TEST_EMOJI_CHOICES else default


def parse_channel_test_modes(raw: str) -> dict:
    """Parse modes string → {channel: (mode, emoji, hops, mqtt_emoji)}.

    ``emoji`` is used for Funk (LoRa), ``mqtt_emoji`` for MQTT/Gateway.
    Examples: ``1=long``, ``2=react:📡``, ``3=react:📡:mqtt=☁️:hops``.
    Legacy ``2=react:👍`` keeps 👍 for Funk; MQTT falls back to the default ☁️.
    """
    out = {}
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        ch, rest = part.split("=", 1)
        ch = ch.strip()
        if not ch.isdigit():
            continue
        rest = rest.strip()
        if not rest:
            continue
        hops = False
        emoji = CHANNEL_TEST_DEFAULT_EMOJI
        mqtt_emoji = CHANNEL_TEST_DEFAULT_MQTT_EMOJI
        if ":" in rest:
            mode, rem = rest.split(":", 1)
            mode = mode.strip().lower()
            for bit in (b.strip() for b in rem.split(":")):
                if not bit:
                    continue
                if bit.lower() == "hops":
                    hops = True
                elif bit.lower().startswith(CHANNEL_TEST_MQTT_TOKEN):
                    mqtt_emoji = bit[len(CHANNEL_TEST_MQTT_TOKEN):].strip()
                else:
                    emoji = bit
        else:
            mode = rest.lower()
        if mode not in ("long", "react"):
            mode = "long"
        if mode == "long":
            out[ch] = ("long", "", False, "")
            continue
        out[ch] = (
            "react",
            _channel_test_pick(emoji, CHANNEL_TEST_DEFAULT_EMOJI),
            hops,
            _channel_test_pick(mqtt_emoji, CHANNEL_TEST_DEFAULT_MQTT_EMOJI),
        )
    return out


def serialize_channel_test_modes(modes: dict) -> str:
    """Serialize {ch: (mode, emoji[, hops[, mqtt_emoji]])} → config string."""
    parts = []
    for ch in sorted(modes.keys(), key=lambda x: (len(str(x)), str(x))):
        entry = tuple(modes[ch])
        mode = str(entry[0] or "long").lower()
        if mode != "react":
            parts.append(f"{ch}=long")
            continue
        emoji = _channel_test_pick(entry[1] if len(entry) > 1 else "", CHANNEL_TEST_DEFAULT_EMOJI)
        hops = bool(entry[2]) if len(entry) > 2 else False
        mqtt_emoji = _channel_test_pick(
            entry[3] if len(entry) > 3 else "", CHANNEL_TEST_DEFAULT_MQTT_EMOJI
        )
        s = f"{ch}=react:{emoji}:{CHANNEL_TEST_MQTT_TOKEN}{mqtt_emoji}"
        if hops:
            s += ":hops"
        parts.append(s)
    return ",".join(parts)


def channel_test_mode(channel_number) -> tuple:
    """Return (mode, emoji, hops_enabled, mqtt_emoji). Default (\"long\", \"\", False, \"\")."""
    try:
        ch = str(int(channel_number))
    except (TypeError, ValueError):
        ch = str(channel_number).strip()
    modes = parse_channel_test_modes(globals().get("channel_test_modes", ""))
    return modes.get(ch, ("long", "", False, ""))


def channel_test_emoji_for(emoji: str, mqtt_emoji: str, via_tunnel: bool) -> str:
    """Reaction emoji: MQTT/Gateway packets use ``mqtt_emoji``, LoRa uses ``emoji``."""
    if via_tunnel:
        return mqtt_emoji or CHANNEL_TEST_DEFAULT_MQTT_EMOJI
    return emoji or CHANNEL_TEST_DEFAULT_EMOJI
