"""
chat_eyes_stream.py - web chatbox + Ollama on the PC. Pi's eyes are drawn by
roboeyes_emotions.py (all emotions, styles and overlays) and every frame is
streamed over WiFi (UDP) to the SSD1306 OLED on the ESP32.

Put this file in the same folder as roboeyes_emotions.py, then:

    pip install fastapi uvicorn ollama pygame
    python chat_eyes_stream.py

Open http://localhost:8000 (or http://<server-ip>:8000 from another device).
Press ESC or close the preview window to quit.
"""
import json, os, queue, socket, threading, time

import ollama
import pygame
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel
import roboeyes_emotions as rb          

try:
    from mpu_receiver import MPUReceiver, ShakeReaction, describe_snapshot, read_file as read_mpu_file
except ImportError:
    MPUReceiver = ShakeReaction = describe_snapshot = read_mpu_file = None

try:
    import discord_notify
except ImportError:
    discord_notify = None

try:
    import discord_oled              # "sent" animation on the OLED after a successful Discord message
except ImportError:
    discord_oled = None

try:
    import mpu_oled                  # show the live MPU values on the OLED when asked in the chat
except ImportError:
    mpu_oled = None

# ======================= SPEECH: imports (added) ==============================
# Extra packages for reading replies aloud (the web chat works without them):
#   pip install numpy sounddevice piper-tts
# Piper also needs a voice file, e.g. voices/en_US-kusal-medium.onnx (+ its .json)
import io, re, subprocess, sys, tempfile, wave
try:
    import numpy as np
    import sounddevice as sd
    SPEECH_LIBS_OK = True
except ImportError as _e:
    SPEECH_LIBS_OK = False
    print('Speech libraries missing (%s) - replies will not be spoken.' % _e)
# ==============================================================================

LLM = 'llama3.2:3b'
PORT = 8000
SCALE = 4                                # preview window = 128*SCALE x 64*SCALE
SHOW_WINDOW = True                       # False = no preview window, OLED only
ESP_HOST = os.environ.get('PI_EYES_HOST') or 'pi-eyes.local'   # pi_control.py passes the robot's IP here
ESP_PORT = 4210
FPS = 20                                 # frames per second sent to the OLED
THRESHOLD = 60                           # brightness cut-off for lit pixels (0-255)
FLIP = False                             # True = rotate picture 180 degrees
MAX_TOKENS = 100                          # shorter = faster
NUM_CTX = 1024                           # smaller context = faster prompt processing

# ======================= SPEECH: settings (added) =============================
ENABLE_VOICE = True                      # False = no spoken replies (web chat + eyes only)
PIPER_VOICE = 'voices/en_US-kusal-medium.onnx'   # Piper voice used to speak
SPEAKER_DEVICE = None                    # None = default speaker, or an index from: python -m sounddevice
SPEECH_LENGTH_SCALE = 1.0                # speaking speed (Piper): 1.0 = normal, 1.2 = a bit slower, 1.5 = slow, 0.9 = faster. Pitch stays the same
SPEAK_MIN_CHARS = 15                     # sentences shorter than this are joined with the next one (avoids choppy speech, e.g. "Mr." / "Oh!")
ROBOT_VOICE = True                       # False = play Piper's normal voice untouched
ROBOT_PITCH = 1.35                        # >1 = higher + faster (small robot), 1.0 = unchanged, <1 = big deep robot
ROBOT_RING_HZ = 140                      # ring-modulator pitch: 30-60 = growly, 70-150 = classic metallic robot
ROBOT_RING_MIX = 0                       # 0 = no ring-mod ... 1 = fully metallic (too high gets hard to understand)
ROBOT_CRUSH_BITS = 16                    # bit-crusher depth: 16 = off, 8 = retro, 5-6 = very crunchy
ROBOT_DOWNSAMPLE = 1                     # sample-and-hold factor: 1 = off, 2-3 = lo-fi "old computer" sound
ROBOT_COMB_MS = 6.0                      # tiny delay in milliseconds that adds a metallic "tube" ring (0 = off)
ROBOT_COMB_GAIN = 0.45                   # strength of that ring: 0 = off, ~0.7 = very resonant
# ==============================================================================

MOODS = ['neutral', 'smile', 'laugh', 'sad', 'angry', 'tired', 'surprised', 'scared',
         'confused', 'love', 'flirt', 'starstruck', 'nervous', 'suspicious', 'smug',
         'evil', 'shy', 'bliss', 'music', 'eyeroll', 'meh', 'cry',
         'dizzy', 'rage', 'alert', 'sleep']

SYSTEM = ('You are Mr. Pi, a small friendly robot with a tiny OLED face.You have ADHD and gets angry or nervous quickly.'
          'You are Fun-loving and Jolly,Witty and Charming,A Bit Mischievous and Naughty, playful and brief. Answer in one,two or three short sentences.'
          'ALWAYS start your reply with your mood in square brackets, then your answer. '
          'Example: [smile] Hello there, nice to see you! '
          'The mood must be one of: ' + ', '.join(MOODS) + '.')

# ======================= SENSOR: let the model read the MPU-6050 (added) ======
# The live values are kept by MPUReceiver (mpu.latest / mpu.snapshot(), and also written to
# mpu_latest.json 5x per second). When the chat message is about the sensor, the current
# reading is added to the system prompt for that one turn, so the model can quote real numbers.
MPU = None                               # set in main() once the receiver is running
SENSOR_WORDS = re.compile(
    r'\b(sensor|mpu|imu|accel\w*|gyro\w*|tilt\w*|orientation|rotat\w*|angle|g-?force|'
    r'motion|moving|movement|shak\w*|still|level|upside|readings?|values?|pitch|roll|yaw|'
    r'spinning|vibrat\w*|how fast|which way)\b', re.I)


def sensor_data():
    """Freshest live reading, or None. Looks at mpu_latest.json first (written by whichever program receives the
    UDP packets - the Control Center window or this server) and then at this server's own receiver."""
    best = None
    candidates = []
    if read_mpu_file is not None:
        candidates.append(read_mpu_file())
    if MPU is not None:
        candidates.append(MPU.snapshot())
    for d in candidates:
        if d and d.get('live') and (best is None or d['age_s'] < best['age_s']):
            best = d
    return best


def sensor_context(text):
    """Extra system-prompt text with the live sensor values, or '' if the question is not about the sensor."""
    if (mpu_oled is not None and mpu_oled.wants_mpu_screen(text)              # asked about the sensor ->
            and not (discord_notify is not None and discord_notify.wants_discord_report(text))):  # (not a Discord send)
        mpu_oled.mpu_screen.trigger()                                          # show the values on the OLED
    if not SENSOR_WORDS.search(text):
        return ''
    d = sensor_data()
    if d is None:
        print('sensor: no live data (checked mpu_latest.json and the local receiver)')
        return ('\n\nSENSOR DATA: your motion sensor is not sending anything right now. If the user asks about it, '
                'say you cannot feel anything at the moment and suggest checking the robot connection. Do not invent numbers.')
    info = describe_snapshot(d)
    print('sensor ->', info)
    return ('\n\nSENSOR DATA (your own body sensor, measured just now):\n' + info +
            '\nIf the user asks about the sensor, answer with these real numbers in your own playful words. '
            'Never invent numbers. Keep the [mood] tag at the start.')

# ======================= DISCORD: send the sensor data when asked (added) =====
# "send the data to discord" in the chat -> one embedded message with all MPU values goes to the
# webhook (see discord_notify.py for setup). Nothing is ever sent unless you ask for it.
def discord_context(text):
    """If the message asks to send the sensor data to Discord, do it now and return extra system-prompt
    text telling the model how it went (so Pi can answer in character). '' for every other message."""
    if discord_notify is None:
        if re.search(r'\bdiscord\b', text, re.I):
            print('[discord] discord_notify.py not found next to chat_eyes_stream.py - nothing sent')
        return ''
    if not discord_notify.wants_discord_report(text):
        why = discord_notify.explain_trigger(text)
        if why:                                        # message mentioned Discord but did not trigger a send
            discord_notify.log('message mentions Discord but was NOT treated as a send request: ' + why)
        return ''
    discord_notify.log('send request detected: %r' % text)
    d = sensor_data()
    if d is None and read_mpu_file is not None:
        d = read_mpu_file()                            # sensor not live: fall back to the last saved reading
        discord_notify.log('sensor is not live - using the last saved reading from Data/mpu_latest.json')
    ok, msg = discord_notify.send_report(d)
    if ok and discord_oled is not None:
        if mpu_oled is not None:
            mpu_oled.mpu_screen.cancel()               # the "sent" animation takes over the OLED
        discord_oled.sent_animation.trigger()          # logo + "SENT" on the OLED, then back to the eyes
    if ok:
        return ('\n\nDISCORD: you just sent your sensor report to the Discord channel. Confirm it in one short '
                'playful sentence. Do not list sensor numbers. Keep the [mood] tag at the start.')
    return ('\n\nDISCORD: you tried to send the sensor report to Discord but it FAILED: %s. Tell the user in '
            'one short sentence, in your own words, and do not pretend it worked. Keep the [mood] tag at the '
            'start.' % msg)
# ==============================================================================

app = FastAPI()
history = []
eye_q = queue.Queue()                    # server thread -> eye loop: (emotion|None, hold_seconds|None)


class ChatIn(BaseModel):
    text: str


def line(obj):
    return json.dumps(obj) + '\n'


def stream_reply(text):
    """Yields NDJSON lines: {"mood": ...}, {"t": "chunk"} ..., {"done": true}"""
    eye_q.put(('thinking', None))
    msgs = [{'role': 'system', 'content': SYSTEM + sensor_context(text) + discord_context(text)}] + history[-9:] + [{'role': 'user', 'content': text}]
    buf, mood_known, say = '', False, ''
    try:
        stream = ollama.chat(model=LLM, messages=msgs, stream=True, keep_alive=-1,
                             options={'temperature': 0.7, 'num_predict': MAX_TOKENS, 'num_ctx': NUM_CTX})
        for part in stream:
            tok = part['message']['content']
            if mood_known:
                say += tok
                yield line({'t': tok})
                continue
            buf += tok
            if ']' in buf and buf.lstrip().startswith('['):         # got "[mood] ..."
                head, _, rest = buf.partition(']')
                mood = rb.ALIASES.get(head.strip('[ ').lower(), 'neutral')
                mood_known = True
            elif len(buf) > 25 or (buf.strip() and not buf.lstrip().startswith('[')):
                mood, rest, mood_known = 'neutral', buf, True        # model ignored the format
            else:
                continue
            eye_q.put((mood, None))                                  # eyes react immediately
            yield line({'mood': mood})
            rest = rest.lstrip()
            if rest:
                say += rest
                yield line({'t': rest})
    except Exception as e:
        eye_q.put(('glitch', 4))
        yield line({'mood': 'glitch'})
        yield line({'t': 'Error talking to the model: %s' % e})
        yield line({'done': True})
        return
    say = say.strip() or 'Hmm, I am not sure.'
    history.extend([{'role': 'user', 'content': text}, {'role': 'assistant', 'content': say}])
    eye_q.put((None, max(4.0, len(say) * 0.08)))                     # hold mood, then go neutral
    yield line({'done': True})


@app.post('/chat')
def chat(body: ChatIn):
    return StreamingResponse(stream_reply(body.text), media_type='application/x-ndjson')


@app.post('/reset')
def reset():
    history.clear()
    eye_q.put(('neutral', None))
    return {'ok': True}


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Chat with Pi</title>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700&family=Playfair+Display:ital,wght@1,600&display=swap" rel="stylesheet">
<style>
  :root {
    --lime: #cfe58c;
    --lime-soft: #d9ec9f;
    --forest: #1a4a42;
    --cream: #f6f1e9;
    --orange: #ff8a5c;
    --peach: #f3dfd0;
    --muted: #8a8f89;
    --line: #eadfd2;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; }
  body {
    font-family: 'Manrope', system-ui, -apple-system, 'Segoe UI', sans-serif;
    background: var(--lime);
    color: var(--forest);
    display: flex; align-items: center; justify-content: center;
    padding: 20px;
  }
  .app {
    width: 100%; max-width: 420px; height: min(820px, 100%);
    background: var(--cream);
    border: 8px solid var(--forest);
    border-radius: 44px;
    display: flex; flex-direction: column;
    overflow: hidden;
    box-shadow: 0 30px 60px -20px rgba(26, 74, 66, .35);
  }

  /* header */
  header { display: flex; align-items: center; gap: 12px; padding: 18px 18px 8px; }
  .avatar {
    width: 48px; height: 48px; border-radius: 16px; background: var(--lime);
    display: grid; place-items: center; flex: none;
  }
  .who { flex: 1; min-width: 0; }
  .name { font-weight: 600; font-size: 16px; display: flex; align-items: center; gap: 6px; }
  .check { width: 18px; height: 18px; border-radius: 50%; background: var(--lime); display: grid; place-items: center; }
  .status { font-size: 13px; display: flex; align-items: center; gap: 6px; margin-top: 2px; }
  .status i { width: 6px; height: 6px; border-radius: 50%; background: var(--orange); display: block; }
  .icon-btn {
    width: 48px; height: 48px; border: 0; border-radius: 16px; cursor: pointer;
    background: var(--orange); color: #fff; display: grid; place-items: center; flex: none;
    transition: transform .15s ease;
  }
  .icon-btn:hover { transform: scale(1.05); }
  .icon-btn:active { transform: scale(.95); }

  /* log */
  #log {
    flex: 1; overflow-y: auto; padding: 8px 16px 16px;
    display: flex; flex-direction: column; gap: 12px;
    scrollbar-width: thin; scrollbar-color: var(--line) transparent;
  }
  .day { text-align: center; font-size: 12px; font-weight: 500; letter-spacing: .06em; color: var(--muted); margin: 10px 0 2px; }
  .card {
    background: #fff; border-radius: 22px; padding: 12px;
    display: flex; gap: 14px; align-items: center;
  }
  .card .pic {
    width: 84px; height: 84px; border-radius: 16px; flex: none;
    background: linear-gradient(135deg, var(--lime-soft), var(--lime));
    display: grid; place-items: center;
  }
  .card h3 {
    margin: 0 0 4px; font-family: 'Playfair Display', Georgia, serif;
    font-style: italic; font-weight: 600; font-size: 24px;
  }
  .card p { margin: 0; font-size: 13px; line-height: 1.5; }
  .card .sub { display: flex; align-items: center; gap: 5px; margin-top: 6px; }

  .msg { display: flex; flex-direction: column; max-width: 80%; animation: pop .18s ease-out; }
  .msg.me { align-self: flex-end; align-items: flex-end; }
  .msg.bot { align-self: flex-start; align-items: flex-start; }
  .bubble {
    padding: 14px 18px; border-radius: 22px; font-size: 15px; line-height: 1.5;
    white-space: pre-wrap; overflow-wrap: anywhere;
  }
  .bot .bubble { background: #fff; border-bottom-left-radius: 8px; }
  .me .bubble { background: var(--lime); border-bottom-right-radius: 8px; }
  .bubble small { display: block; margin-top: 6px; font-size: 12px; font-weight: 500; color: var(--muted); }
  .time { font-size: 11px; color: var(--muted); margin: 5px 8px 0; }
  .typing { display: flex; gap: 5px; padding: 18px 20px; }
  .typing span {
    width: 7px; height: 7px; border-radius: 50%; background: var(--lime);
    animation: bounce 1s infinite ease-in-out;
  }
  .typing span:nth-child(2) { animation-delay: .15s; }
  .typing span:nth-child(3) { animation-delay: .3s; }
  @keyframes bounce { 0%, 60%, 100% { transform: translateY(0); opacity: .5; } 30% { transform: translateY(-5px); opacity: 1; } }
  @keyframes pop { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }

  /* composer */
  form {
    display: flex; align-items: center; gap: 10px;
    padding: 12px 14px calc(14px + env(safe-area-inset-bottom, 0px));
    background: #fff; border-top-left-radius: 28px; border-top-right-radius: 28px;
  }
  #t {
    flex: 1; min-width: 0; height: 48px; padding: 0 18px; font: inherit; font-size: 15px;
    color: var(--forest); background: #fff; border: 1.5px solid var(--line); border-radius: 16px; outline: none;
  }
  #t::placeholder { color: var(--muted); }
  #t:focus { border-color: var(--forest); }
  #send {
    width: 48px; height: 48px; border: 0; border-radius: 16px; cursor: pointer; flex: none;
    background: var(--lime); color: var(--forest); display: grid; place-items: center;
    transition: transform .15s ease;
  }
  #send:hover { transform: scale(1.05); }
  #send:active { transform: scale(.95); }
  :focus-visible { outline: 2px solid var(--forest); outline-offset: 2px; }

  @media (max-width: 480px) {
    body { padding: 0; }
    .app { height: 100%; max-width: none; border-width: 0; border-radius: 0; }
  }
  @media (prefers-reduced-motion: reduce) { * { animation: none !important; transition: none !important; } }
</style></head>
<body>
<div class="app">
  <header>
    <div class="avatar">
      <svg width="26" height="26" viewBox="0 0 24 24" fill="#1a4a42"><ellipse cx="12" cy="16" rx="5" ry="4.2"/><ellipse cx="5.5" cy="11" rx="2" ry="2.6"/><ellipse cx="9.5" cy="6.5" rx="2" ry="2.6"/><ellipse cx="14.5" cy="6.5" rx="2" ry="2.6"/><ellipse cx="18.5" cy="11" rx="2" ry="2.6"/></svg>
    </div>
    <div class="who">
      <div class="name">Pi
        <span class="check"><svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="#1a4a42" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg></span>
      </div>
      <div class="status"><i></i>Online</div>
    </div>
    <button type="button" id="r" class="icon-btn" title="Start a new chat" aria-label="Start a new chat">
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/></svg>
    </button>
  </header>

  <div id="log">
    <div class="day">TODAY</div>

  </div>

  <form id="f">
    <input id="t" autocomplete="off" placeholder="Type a message..." autofocus>
    <button id="send" aria-label="Send">
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 3L3 10.5l7 3 3 7z"/><path d="M21 3l-11 10.5"/></svg>
    </button>
  </form>
</div>

<script>
  const log = document.getElementById('log'), t = document.getElementById('t');
  const clock = () => new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
  function add(cls, text) {
    const wrap = document.createElement('div');
    wrap.className = 'msg ' + cls;
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    const time = document.createElement('div');
    time.className = 'time'; time.textContent = clock();
    wrap.append(bubble, time);
    if (text === null) {
      bubble.classList.add('typing');
      bubble.innerHTML = '<span></span><span></span><span></span>';
    } else {
      bubble.textContent = text;
    }
    log.appendChild(wrap); log.scrollTop = log.scrollHeight;
    return bubble;
  }
  document.getElementById('f').onsubmit = async e => {
    e.preventDefault();
    const text = t.value.trim();
    if (!text) return;
    t.value = '';
    add('me', text);
    const bot = add('bot', null);
    const body = document.createElement('span'), tag = document.createElement('small');
    let started = false;
    try {
      const r = await fetch('/chat', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text})});
      const reader = r.body.getReader(), dec = new TextDecoder();
      let pending = '';
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        pending += dec.decode(value, {stream: true});
        const lines = pending.split('\\n'); pending = lines.pop();
        for (const l of lines) {
          if (!l.trim()) continue;
          const j = JSON.parse(l);
          if (!started) {
            bot.classList.remove('typing'); bot.textContent = '';
            bot.append(body, tag); started = true;
          }
          if (j.mood) tag.textContent = j.mood;
          if (j.t) body.textContent += j.t;
          log.scrollTop = log.scrollHeight;
        }
      }
    } catch (err) {
      bot.classList.remove('typing'); bot.textContent = 'Error: ' + err;
    }
  };
  document.getElementById('r').onclick = async () => {
    await fetch('/reset', {method: 'POST'});
    log.querySelectorAll('.msg').forEach(m => m.remove());
  };
</script></body></html>"""


@app.get('/', response_class=HTMLResponse)
def index():
    return PAGE


def warm_up():
    """Load the model into memory now so the first message isn't slow."""
    try:
        ollama.chat(model=LLM, messages=[{'role': 'user', 'content': 'hi'}], keep_alive=-1,
                    options={'num_predict': 1, 'num_ctx': NUM_CTX})
        print('Model loaded.')
    except Exception as e:
        print('Warm-up failed:', e)


def start_server():
    config = uvicorn.Config(app, host='0.0.0.0', port=PORT, log_level='warning')
    threading.Thread(target=uvicorn.Server(config).run, daemon=True).start()
    threading.Thread(target=warm_up, daemon=True).start()
    print('Chat open at http://localhost:%d' % PORT)


def pack_frame(surf):
    """128x64 pygame surface -> 1024 bytes in SSD1306 page layout (what the ESP32 expects)."""
    w, h = surf.get_size()
    try:
        raw = pygame.image.tobytes(surf, 'RGB')
    except AttributeError:                                  # older pygame
        raw = pygame.image.tostring(surf, 'RGB')
    buf = bytearray(w * h // 8)
    thr = THRESHOLD
    for y in range(h):
        yy = h - 1 - y if FLIP else y
        base, bit, row = (yy >> 3) * w, 1 << (yy & 7), y * w * 3
        for x in range(w):
            i = row + x * 3
            if raw[i] > thr or raw[i + 1] > thr or raw[i + 2] > thr:
                buf[base + (w - 1 - x if FLIP else x)] |= bit
    return bytes(buf)


# ======================= SPEECH: read replies aloud (added) ===================
# How it works (3 stages, each in its own thread, so they overlap = low lag):
#
#   web chat -> stream_reply() (unchanged) -> wrapper below cuts the reply into
#   SENTENCES while the LLM is still typing
#        |
#        v  speak_q
#   synth_loop thread: Piper text -> audio, + robot effect   (sentence 2 is made
#        |                                                    while sentence 1 plays)
#        v  play_q
#   play_loop thread: speakers
#
# Why it is fast: (1) Pi starts talking after the FIRST sentence, not after the
# whole reply; (2) Piper is loaded ONCE and kept in memory instead of being
# started from scratch for every reply; (3) synthesis and playback overlap.
#
# Listening (microphone / wake word) has been removed for now. Type in the web
# chat and Pi reads its answers out loud.
#
# Where to tweak things later:
#   * the voice / speed ................................. PIPER_VOICE, SPEECH_LENGTH_SCALE, tts()
#   * robot / mouse effect .............................. ROBOT_* settings, robotize(), apply_voice_fx()
#   * output device / playback .......................... SPEAKER_DEVICE, play()
#   * when speaking starts (sentence splitting) ......... SPEAK_MIN_CHARS, SENTENCE_END, stream_reply() wrapper
#   * eye behaviour while talking ....................... play_loop()

speak_q = queue.Queue()                  # (sentence, mood) waiting for Piper.  (None, mood) = "reply finished"
play_q = queue.Queue(maxsize=4)          # (samples, rate, mood) ready for the speakers.  (None, None, mood) = "reply finished"

SENTENCE_END = re.compile(r'(?<=[.!?\u2026])\s+')   # a sentence ends at . ! ? followed by a space

_piper_voice = None                      # Piper voice kept loaded in memory (None = use the slower command-line fallback)
_piper_cfg = None


def load_voice():
    """Load Piper once, in this process, and warm it up so the first sentence isn't slow.
    If this fails (e.g. old piper version) tts() falls back to the command line."""
    global _piper_voice, _piper_cfg
    try:
        from piper import PiperVoice, SynthesisConfig
        _piper_voice = PiperVoice.load(PIPER_VOICE)
        _piper_cfg = SynthesisConfig(length_scale=SPEECH_LENGTH_SCALE)   # >1 = slower speech
        for _ in _piper_voice.synthesize('Hi.', _piper_cfg):              # warm-up (result thrown away)
            pass
        print('Piper voice loaded.')
    except Exception as e:
        _piper_voice = None
        print('Fast Piper unavailable (%s) - using the slower command-line Piper.' % e)


def tts(text):
    """text -> (int16 mono samples, sample rate). Uses the loaded Piper voice; falls back to the
    Piper command line if it could not be loaded. Slow/robotic? Try another .onnx voice."""
    if _piper_voice is not None:
        parts = [c.audio_int16_array.reshape(-1) for c in _piper_voice.synthesize(text, _piper_cfg)]
        data = np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
        return data, _piper_voice.config.sample_rate
    # ---- slow fallback: start Piper from scratch for every sentence ----
    with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
        path = f.name
    try:
        subprocess.run([sys.executable, '-m', 'piper', '-m', PIPER_VOICE, '-f', path,
                        '--length-scale', str(SPEECH_LENGTH_SCALE)],
                       input=text.encode(), check=True)
        with wave.open(path) as w:
            rate, ch = w.getframerate(), w.getnchannels()
            data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if ch > 1:
            data = data.reshape(-1, ch).mean(axis=1).astype(np.int16)
        return data, rate
    finally:
        if os.path.exists(path):
            os.remove(path)


def robotize(x, rate):
    """Turn a normal voice into a small robot. x = mono float32 samples in -1..1.
    Returns (processed samples, playback rate). Each step below is independent:
    comment a line out or set its ROBOT_* value to the "off" setting to remove it."""
    n = len(x)
    t = np.arange(n) / float(rate)

    # 1) Pitch + speed: playing the same samples at a higher rate makes the voice
    #    smaller/faster (like a tiny robot). Done at the end by returning a new rate.
    out_rate = int(rate * ROBOT_PITCH)

    # 2) Ring modulation: multiply the voice by a sine wave. This creates the
    #    classic metallic / Dalek sound. MIX blends it with the clean voice.
    if ROBOT_RING_MIX > 0:
        carrier = np.sin(2 * np.pi * ROBOT_RING_HZ * t)
        x = x * (1 - ROBOT_RING_MIX) + x * carrier * ROBOT_RING_MIX

    # 3) Comb filter: add a very short delayed copy of the signal. The tiny delay
    #    makes certain frequencies ring, which sounds like a speaker inside a metal tube.
    d = int(rate * ROBOT_COMB_MS / 1000.0)
    if d > 0 and ROBOT_COMB_GAIN > 0 and n > d:
        delayed = np.zeros_like(x)
        delayed[d:] = x[:-d]
        x = x + ROBOT_COMB_GAIN * delayed

    # 4) Lo-fi: hold every Nth sample (cheap "old computer" sample rate) ...
    if ROBOT_DOWNSAMPLE > 1:
        x = np.repeat(x[::ROBOT_DOWNSAMPLE], ROBOT_DOWNSAMPLE)[:n]

    # 5) ... and reduce the bit depth (bit-crusher, adds the digital crunch).
    if ROBOT_CRUSH_BITS < 16:
        half = 2 ** (ROBOT_CRUSH_BITS - 1)
        x = np.round(x * half) / half

    # 6) Normalise so effects never clip, leave a little headroom.
    peak = float(np.max(np.abs(x))) if n else 0.0
    if peak > 0:
        x = x / peak * 0.9
    return x, out_rate


def apply_voice_fx(data, rate):
    """int16 samples -> int16 samples with the robot effect (if ROBOT_VOICE is on).
    `data` is the raw sound array - this is where you can add any other processing
    (volume, filters, effects) before it is played. Runs in the synth thread, so it
    never delays playback of the sentence before it."""
    if ROBOT_VOICE and len(data):
        x, rate = robotize(data.astype(np.float32) / 32768.0, rate)
        data = (x * 32767).astype(np.int16)                   # back to 16-bit for the speaker
    return data, rate


def play(data, rate):
    """Play int16 mono samples on SPEAKER_DEVICE and wait until finished."""
    sd.play(data, rate, device=SPEAKER_DEVICE)
    sd.wait()


def synth_loop():
    """Thread 1: sentence text -> audio (Piper + effect) -> play_q."""
    load_voice()
    while True:
        text, mood = speak_q.get()
        if text is None:                     # end of a reply: tell the player (keeps the order)
            play_q.put((None, None, mood))
            continue
        text = text.replace('*', '').strip()     # never read markdown stars aloud
        if not any(c.isalnum() for c in text):
            continue                         # nothing speakable (just punctuation)
        try:
            data, rate = tts(text)
            data, rate = apply_voice_fx(data, rate)
            print('says:', text, '[%s]' % mood)
            if len(data):
                play_q.put((data, rate, mood))
        except Exception as e:
            print('speech error:', e)


def play_loop():
    """Thread 2: play ready audio, one sentence after another, and drive the eyes."""
    while True:
        data, rate, mood = play_q.get()
        if data is None:                     # reply finished
            eye_q.put((None, 1.0))           # back to neutral 1 s after speech ends
            continue
        try:
            eye_q.put((mood, None))          # keep the mood on the eyes while speaking
            play(data, rate)
        except Exception as e:
            print('playback error:', e)
            eye_q.put(('neutral', None))


_original_stream_reply = stream_reply    # keep the original generator untouched


def _queue_sentences(pending, mood):
    """Send every COMPLETE sentence in `pending` to Piper; return the unfinished rest."""
    *done, rest = SENTENCE_END.split(pending)
    carry = ''
    for sent in done:
        carry = (carry + ' ' + sent).strip()
        if len(carry) >= SPEAK_MIN_CHARS:    # too-short bits wait and are joined to the next sentence
            speak_q.put((carry, mood))
            carry = ''
    return (carry + ' ' + rest).strip() if carry else rest


def stream_reply(text):                  # noqa: F811 - deliberately replaces the name used by /chat
    """Wraps the original stream_reply(): passes every line through to the web page
    exactly as before, and ALSO sends each finished sentence to be spoken right away
    (Pi starts talking while the model is still writing the rest)."""
    mood, pending = 'neutral', ''
    speak = ENABLE_VOICE and SPEECH_LIBS_OK
    for ln in _original_stream_reply(text):
        j = json.loads(ln)
        if 'mood' in j:
            mood = j['mood']
            if mood == 'glitch':             # model error - don't read the error aloud
                speak = False
        if speak and 't' in j:
            pending = _queue_sentences(pending + j['t'], mood)
        yield ln                         # the browser still gets the live stream
    if speak:
        if pending.strip():
            speak_q.put((pending.strip(), mood))   # last sentence (no trailing space to split on)
        speak_q.put((None, mood))        # marks the end of this reply


def start_speech():
    """Start the speech threads (called once from main())."""
    if not ENABLE_VOICE:
        print('Speech disabled (ENABLE_VOICE = False).')
        return
    if not SPEECH_LIBS_OK:
        return
    threading.Thread(target=synth_loop, daemon=True).start()
    threading.Thread(target=play_loop, daemon=True).start()
    print('Speech ready - replies will be read aloud.')
# ==============================================================================



def main():
    if not SHOW_WINDOW:
        os.environ['SDL_VIDEODRIVER'] = 'dummy'
    pygame.init()
    eyes = rb.RoboEyes()
    screen = pygame.display.set_mode((eyes.sw * SCALE, eyes.sh * SCALE))
    pygame.display.set_caption('Pi - eyes preview (chat at http://localhost:%d)' % PORT)
    clock = pygame.time.Clock()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    esp_addr, next_resolve = None, 0.0
    last_frame, last_sent = None, 0.0

    state = {'autoblink': True, 'idle': False, 'curiosity': True, 'cyclops': True,
             'tint': True, 'color': rb.CYAN, 'demo': False, 'demo_i': 0, 'demo_t': 0.0}
    eyes.set_autoblink(True, 3, 2)
    rb.run_command(eyes, 'boot', state)

    start_server()
    start_speech()                       # NEW: read replies aloud (see SPEECH section)
    if discord_notify is not None:
        discord_notify.startup_check()   # prints whether the Discord webhook is ready

    # ---- MPU-6050: shake the robot -> angry wobble while shaking, then dizzy ----
    global MPU
    shake = ShakeReaction() if MPUReceiver is not None else None
    if shake:
        MPU = MPUReceiver(on_shake=shake.shake)      # also writes mpu_latest.json continuously
        MPU.start()
    pending = None                       # chat mood that arrived during the shake reaction

    revert_at = None

    running = True
    while running:
        dt = clock.tick(FPS) / 1000.0

        for ev in pygame.event.get():
            if ev.type == pygame.QUIT or (ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE):
                running = False

        step = shake.update() if shake else None
        if step in ('wobble', 'dizzy'):
            rb.run_command(eyes, step, state)
            revert_at = None
        elif step == 'end':
            emotion, hold = pending or ('neutral', None)
            pending = None
            rb.run_command(eyes, emotion or 'neutral', state)
            revert_at = time.time() + hold if hold else None

        while True:
            try:
                emotion, hold = eye_q.get_nowait()
            except queue.Empty:
                break
            if shake and shake.active:       # shake reaction has priority over chat moods
                pending = (emotion or (pending[0] if pending else None), hold)
                continue
            if emotion:
                rb.run_command(eyes, emotion, state)
            revert_at = time.time() + hold if hold else None

        if revert_at and time.time() >= revert_at:
            rb.run_command(eyes, 'neutral', state)
            revert_at = None

        eyes.update(dt)
        small = eyes.render()
        if mpu_oled is not None:                             # MPU values page (returns the eyes when idle)
            small = mpu_oled.mpu_screen.frame(time.time(), small, sensor_data)
        if discord_oled is not None:                         # Discord "sent" animation (returns the eyes when idle)
            small = discord_oled.sent_animation.frame(time.time(), small)

        if SHOW_WINDOW:
            pygame.transform.scale(small, screen.get_size(), screen)
            pygame.display.flip()

        now = time.time()
        if esp_addr is None and now >= next_resolve:         # find the ESP32 (retry every 5 s)
            next_resolve = now + 5
            try:
                esp_addr = socket.gethostbyname(ESP_HOST)
                print('Streaming eyes to %s (%s:%d)' % (ESP_HOST, esp_addr, ESP_PORT))
            except OSError as e:
                print('Cannot find %s yet (%s) - use the IP shown on the OLED' % (ESP_HOST, e))
        if esp_addr:
            frame = pack_frame(small)
            if frame != last_frame or now - last_sent > 1.0:  # skip unchanged frames, 1 s keep-alive
                try:
                    sock.sendto(frame, (esp_addr, ESP_PORT))
                except OSError as e:
                    print('send failed:', e)
                last_frame, last_sent = frame, now

    pygame.quit()
    os._exit(0)


if __name__ == '__main__':
    main()
