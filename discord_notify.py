"""
discord_notify.py - send the latest MPU-6050 reading to a Discord channel as a nice embed.

Used by chat_eyes_stream.py: when you ask Pi in the chat to send the sensor data to Discord,
wants_discord_report(text) is True and send_report(data) posts one embedded message.

Setup (the webhook URL is a secret - anyone who has it can post to your channel, so it is NOT in the code):
    1. Discord: Channel settings -> Integrations -> Webhooks -> New Webhook -> Copy Webhook URL
    2. Create a text file called  discord.txt  in the same folder as this script and paste the URL in it
       (just the URL, one line).
    3. discord.txt is listed in .gitignore, so it will not be uploaded to GitHub.

Only the standard library is used - nothing extra to pip install.
"""
import json, os, re, time, urllib.error, urllib.request
from datetime import datetime, timezone

WEBHOOK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'discord.txt')
BOT_NAME = 'Mr. Pi'
COOLDOWN_S = 5.0                          # ignore a second "send" within this many seconds (no spam)

# --- when does a chat message count as "send the data to Discord"? ------------------------------
# Needs: the word discord/webhook + a "send" verb (and no "don't" / "never")
_WHERE = re.compile(r'\b(discord|webhook)\b', re.I)
_VERB = re.compile(r'\b(send|post|share|push|upload|forward|report|drop|ping|dm|message)\b', re.I)
_WHAT = re.compile(r'\b(data|values?|readings?|sensor|mpu|imu|report|stats?|status|numbers|telemetry|'
                   r'tilt|accel\w*|gyro\w*)\b', re.I)
_NEGATED = re.compile(r"\b(don'?t|do not|dont|never|stop|no need)\b", re.I)

_last_sent = 0.0


def log(*a):
    """All Discord messages in the console start with [discord]."""
    print('[discord]', *a, flush=True)


def _mask(url):
    """Show enough of the URL to recognise it, never the secret token."""
    parts = url.rstrip('/').split('/')
    if len(parts) >= 2 and 'webhooks' in url:
        return '/'.join(parts[:-1]) + '/' + parts[-1][:4] + '...(hidden)'
    return url[:25] + '...'


def explain_trigger(text):
    """Why a message that mentions Discord did NOT trigger a send (for the console)."""
    if not _WHERE.search(text):
        return None
    if _NEGATED.search(text):
        return 'message contains a negation (don\'t / never / stop...)'
    if not _VERB.search(text):
        return 'no send word found (send, post, share, push, upload, forward, report...)'
    return None


def startup_check():
    """Print once at start-up whether Discord is ready."""
    url = webhook_url()
    if not url:
        log('NOT READY - %s is missing or empty. Create it and paste the webhook URL in it.' % WEBHOOK_FILE)
    elif not url.startswith(('https://discord.com/api/webhooks/', 'https://discordapp.com/api/webhooks/',
                             'https://canary.discord.com/api/webhooks/', 'https://ptb.discord.com/api/webhooks/')):
        log('NOT READY - the first line of %s is not a Discord webhook URL: %r' % (WEBHOOK_FILE, url[:40]))
    else:
        log('ready - webhook loaded from %s -> %s' % (WEBHOOK_FILE, _mask(url)))


def wants_discord_report(text):
    """True if the chat message asks Pi to send the sensor data to Discord."""
    # The sensor report is the only thing Pi can send, so "send to discord" is enough (no need to say "data").
    return bool(_WHERE.search(text) and _VERB.search(text) and not _NEGATED.search(text))


def webhook_url():
    """Read the webhook URL from discord.txt (first non-empty line). '' if the file is missing or empty."""
    try:
        with open(WEBHOOK_FILE, 'r', encoding='utf-8-sig') as f:
            for ln in f:
                ln = ln.strip()
                if ln:
                    return ln
    except OSError:
        pass
    return ''


# --- the embed ------------------------------------------------------------------------------------
def _block(rows):
    """[(label, value), ...] -> aligned monospace code block for an embed field."""
    w = max(len(k) for k, _ in rows)
    return '```\n' + '\n'.join('%s  %s' % (k.ljust(w), v) for k, v in rows) + '\n```'


def build_embed(d):
    """MPU snapshot dict (same format as Data/mpu_latest.json) -> Discord embed dict."""
    a, g, t = d['accel_g'], d['gyro_dps'], d['tilt_deg']
    live = bool(d.get('live'))
    status = str(d.get('status', 'unknown'))
    age = d.get('age_s')

    if not live:
        color, icon, note = 0x95A5A6, '\u26AA', 'Sensor was not live - these are the last known values.'   # grey
    elif 'shak' in status:
        color, icon, note = 0xED4245, '\U0001F534', None                                                  # red
    elif status == 'moving':
        color, icon, note = 0xFAA61A, '\U0001F7E0', None                                                  # orange
    else:
        color, icon, note = 0x57F287, '\U0001F7E2', None                                                  # green

    fields = [
        {'name': '\U0001F4E1 Status', 'value': '%s `%s`' % (icon, status), 'inline': True},
        {'name': '\U0001F4A5 Shakes', 'value': '`%s`' % d.get('shakes_detected', 0), 'inline': True},
        {'name': '\u23F1\uFE0F Data age', 'value': '`%s s`' % ('?' if age is None else '%.1f' % age), 'inline': True},
        {'name': '\U0001F680 Acceleration (g)', 'inline': False, 'value': _block([
            ('x', '%+.3f' % a['x']), ('y', '%+.3f' % a['y']), ('z', '%+.3f' % a['z']),
            ('total', '%.3f  (1.00 = standing still)' % a['total'])])},
        {'name': '\U0001F300 Gyroscope (\u00B0/s)', 'inline': True, 'value': _block([
            ('x', '%+.1f' % g['x']), ('y', '%+.1f' % g['y']), ('z', '%+.1f' % g['z'])])},
        {'name': '\U0001F4D0 Tilt (\u00B0)', 'inline': True, 'value': _block([
            ('roll', '%+.1f' % t['roll']), ('pitch', '%+.1f' % t['pitch'])])},
    ]
    if d.get('raw'):
        fields.append({'name': '\U0001F522 Raw sensor values', 'inline': False,
                       'value': '`%s`' % ', '.join(str(v) for v in d['raw'])})

    embed = {
        'title': '\U0001F916 Mr. Pi \u2013 MPU-6050 report',
        'description': note or 'Fresh reading from my motion sensor, as requested!',
        'color': color,
        'fields': fields,
        'footer': {'text': 'offline_AI_robot \u2022 MPU-6050'},
    }
    try:
        embed['timestamp'] = datetime.fromtimestamp(float(d['time']), tz=timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError, OSError):
        embed['timestamp'] = datetime.now(timezone.utc).isoformat()
    return embed


# --- sending --------------------------------------------------------------------------------------
def send_report(d, url=None):
    """Post the embed. Returns (ok, short_message). Never raises; the secret URL is never printed."""
    global _last_sent
    url = url or webhook_url()
    if not url:
        log('FAILED - no webhook URL. Put it in %s' % WEBHOOK_FILE)
        return False, 'no webhook configured'
    if not url.startswith(('http://', 'https://')):
        log('FAILED - the first line of %s is not a URL: %r' % (WEBHOOK_FILE, url[:40]))
        return False, 'the webhook in discord.txt is not a valid URL'
    if not d:
        log('FAILED - no sensor data (Data/mpu_latest.json missing or unreadable)')
        return False, 'no sensor data available'
    now = time.time()
    if now - _last_sent < COOLDOWN_S:
        log('SKIPPED - sent %.1f s ago (cooldown %.0f s)' % (now - _last_sent, COOLDOWN_S))
        return False, 'already sent a moment ago'
    try:
        body = json.dumps({'username': BOT_NAME, 'embeds': [build_embed(d)]}).encode('utf-8')
    except (KeyError, TypeError, ValueError) as e:
        log('FAILED - sensor data is incomplete, missing %s' % e)
        return False, 'sensor data is incomplete (%s)' % e
    log('sending to %s (sensor status: %s, live: %s, age: %s s) ...'
        % (_mask(url), d.get('status'), d.get('live'), d.get('age_s')))
    req = urllib.request.Request(url, data=body, method='POST', headers={
        'Content-Type': 'application/json',
        'User-Agent': 'MrPi-Robot/1.0',          # Discord rejects the default Python user agent
    })
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            if 200 <= r.status < 300:
                _last_sent = now
                log('SUCCESS - Discord answered HTTP %d in %.0f ms (message delivered)' % (r.status, (time.time() - t0) * 1000))
                return True, 'sent'
            log('FAILED - Discord answered HTTP %d' % r.status)
            return False, 'Discord answered HTTP %d' % r.status
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode('utf-8', 'replace')[:300]
        except Exception:
            detail = ''
        hint = {400: 'Discord did not accept the message format', 401: 'webhook token is invalid',
                403: 'blocked / not allowed', 404: 'webhook was deleted or the URL is wrong (re-copy it)',
                429: 'Discord rate limit - try again shortly'}.get(e.code, 'HTTP %d' % e.code)
        log('FAILED - HTTP %d: %s. Discord said: %s' % (e.code, hint, detail or '(nothing)'))
        return False, 'Discord refused it (%s)' % hint
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, 'reason', e)
        log('FAILED - could not reach Discord: %s (check the internet connection / firewall / proxy)' % reason)
        return False, 'could not reach Discord (%s)' % reason


if __name__ == '__main__':
    # Quick test:  python discord_notify.py     (sends whatever is in Data/mpu_latest.json)
    try:
        from mpu_receiver import read_file
        data = read_file()
    except ImportError:
        data = None
    print(send_report(data))
