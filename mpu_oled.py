"""
mpu_oled.py - show the live MPU-6050 values on the 128x64 OLED when you ask for them in the chat.

chat_eyes_stream.py calls  mpu_oled.mpu_screen.trigger()  when your message asks about the sensor
(e.g. "what are the MPU values?", "how much are you tilted?").  The main loop then swaps the eye frame
for this screen for SHOW_S seconds (values keep updating live), then the eyes come back.

    MPU-6050          MOVING        <- inverted title bar + status
    ACCEL g
    X+0.02 Y-0.19 Z+1.38
    GYRO DEG/S
    X-0.2  Y+2.4  Z-0.3
    TILT DEG
    ROLL -7.8 PITCH -0.7
    SHAKES 4  TOT 1.39G

Only pygame is needed (the 5x7 pixel font is built in).
Preview without the robot:   python mpu_oled.py      (writes mpu_oled_preview.png)
"""
import re

W, H = 128, 64
WHITE, BLACK = (255, 255, 255), (0, 0, 0)

SHOW_S = 8.0          # how long the values stay on the OLED after you ask
T_IN = 0.15           # shutter open  (seconds)
T_OUT = 0.20          # shutter close (seconds)

# Which chat messages put the values on the OLED. Stricter than the LLM's sensor words on purpose, so
# everyday words such as "still" or "level" do not pop the screen up. Add your own words here.
OLED_WORDS = re.compile(
    r'\b(sensor|mpu|imu|accel\w*|gyro\w*|tilt\w*|orientation|g-?force|shak\w*|readings?|pitch|roll|yaw|'
    r'vibrat\w*|motion|movement|moving|upside|spinning|rotat\w*|which way|how fast)\b', re.I)


def wants_mpu_screen(text):
    return bool(OLED_WORDS.search(text))


# ---------------------------------------------------------------------------------------------------
# 5x7 pixel font (one 6x8 cell per character -> 21 columns x 8 rows on 128x64)
_FONT = """
0:
.###.
#...#
#..##
#.#.#
##..#
#...#
.###.
1:
..#..
.##..
..#..
..#..
..#..
..#..
.###.
2:
.###.
#...#
....#
...#.
..#..
.#...
#####
3:
.###.
#...#
....#
..##.
....#
#...#
.###.
4:
...#.
..##.
.#.#.
#..#.
#####
...#.
...#.
5:
#####
#....
####.
....#
....#
#...#
.###.
6:
..##.
.#...
#....
####.
#...#
#...#
.###.
7:
#####
....#
...#.
..#..
.#...
.#...
.#...
8:
.###.
#...#
#...#
.###.
#...#
#...#
.###.
9:
.###.
#...#
#...#
.####
....#
...#.
.##..
A:
.###.
#...#
#...#
#####
#...#
#...#
#...#
B:
####.
#...#
#...#
####.
#...#
#...#
####.
C:
.###.
#...#
#....
#....
#....
#...#
.###.
D:
###..
#..#.
#...#
#...#
#...#
#..#.
###..
E:
#####
#....
#....
####.
#....
#....
#####
F:
#####
#....
#....
####.
#....
#....
#....
G:
.###.
#...#
#....
#.###
#...#
#...#
.###.
H:
#...#
#...#
#...#
#####
#...#
#...#
#...#
I:
.###.
..#..
..#..
..#..
..#..
..#..
.###.
J:
..###
...#.
...#.
...#.
...#.
#..#.
.##..
K:
#...#
#..#.
#.#..
##...
#.#..
#..#.
#...#
L:
#....
#....
#....
#....
#....
#....
#####
M:
#...#
##.##
#.#.#
#.#.#
#...#
#...#
#...#
N:
#...#
##..#
#.#.#
#..##
#...#
#...#
#...#
O:
.###.
#...#
#...#
#...#
#...#
#...#
.###.
P:
####.
#...#
#...#
####.
#....
#....
#....
Q:
.###.
#...#
#...#
#...#
#.#.#
#..#.
.##.#
R:
####.
#...#
#...#
####.
#.#..
#..#.
#...#
S:
.####
#....
#....
.###.
....#
....#
####.
T:
#####
..#..
..#..
..#..
..#..
..#..
..#..
U:
#...#
#...#
#...#
#...#
#...#
#...#
.###.
V:
#...#
#...#
#...#
#...#
#...#
.#.#.
..#..
W:
#...#
#...#
#...#
#.#.#
#.#.#
##.##
#...#
X:
#...#
#...#
.#.#.
..#..
.#.#.
#...#
#...#
Y:
#...#
#...#
.#.#.
..#..
..#..
..#..
..#..
Z:
#####
....#
...#.
..#..
.#...
#....
#####
+:
.....
..#..
..#..
#####
..#..
..#..
.....
-:
.....
.....
.....
#####
.....
.....
.....
.:
.....
.....
.....
.....
.....
.##..
.##..
/:
.....
....#
...#.
..#..
.#...
#....
.....
|:
..#..
..#..
..#..
..#..
..#..
..#..
..#..
"""


def _parse_font():
    glyphs, ch, rows = {}, None, []
    for line in _FONT.strip().splitlines():
        line = line.strip()
        if len(line) == 2 and line[1] == ':':
            ch, rows = line[0], []
            glyphs[ch] = rows
        elif ch is not None and line:
            rows.append(line)
    glyphs[' '] = ['.....'] * 7
    return glyphs


_GLYPHS = _parse_font()
_cache = {}


def _glyph(ch, fg):
    """5x7 surface of one character in colour fg (black pixels are transparent for white text and vice versa)."""
    import pygame
    key = (ch, fg)
    if key not in _cache:
        rows = _GLYPHS.get(ch.upper()) or _GLYPHS['-']
        key_col = BLACK if fg == WHITE else WHITE
        s = pygame.Surface((5, 7))
        s.fill(key_col)
        for y, row in enumerate(rows):
            for x, c in enumerate(row):
                if c == '#':
                    s.set_at((x, y), fg)
        s.set_colorkey(key_col)
        _cache[key] = s
    return _cache[key]


def draw_text(surf, text, x, y, fg=WHITE):
    for i, ch in enumerate(text):
        px = x + i * 6
        if px + 5 > surf.get_width():
            break
        surf.blit(_glyph(ch, fg), (px, y))


def _num(v, dec):
    s = '%+.*f' % (dec, v)
    return s if len(s) <= 5 else '%+.0f' % v          # keep every number <= 5 characters wide


# ---------------------------------------------------------------------------------------------------
def render_values(d):
    """The values page for one snapshot dict (same format as Data/mpu_latest.json)."""
    import pygame
    s = pygame.Surface((W, H))
    s.fill(BLACK)
    a, g, t = d['accel_g'], d['gyro_dps'], d['tilt_deg']
    status = {'BEING SHAKEN': 'SHAKEN'}.get(str(d.get('status', '')).upper(), str(d.get('status', '')).upper())[:12]

    s.fill(WHITE, (0, 0, W, 8))                                           # inverted title bar
    draw_text(s, 'MPU-6050', 1, 0, BLACK)
    draw_text(s, status, W - 1 - 6 * len(status), 0, BLACK)

    draw_text(s, 'ACCEL G', 0, 9)
    draw_text(s, 'X%s Y%s Z%s' % (_num(a['x'], 2), _num(a['y'], 2), _num(a['z'], 2)), 0, 17)
    draw_text(s, 'GYRO DEG/S', 0, 25)
    draw_text(s, 'X%s Y%s Z%s' % (_num(g['x'], 1), _num(g['y'], 1), _num(g['z'], 1)), 0, 33)
    draw_text(s, 'TILT DEG', 0, 41)
    draw_text(s, 'ROLL %s PITCH %s' % (_num(t['roll'], 1), _num(t['pitch'], 1)), 0, 49)
    draw_text(s, 'SHAKES %d  TOT %.2fG' % (min(int(d.get('shakes_detected', 0)), 999), a['total']), 0, 57)
    return s


def render_no_data():
    import pygame
    s = pygame.Surface((W, H))
    s.fill(BLACK)
    s.fill(WHITE, (0, 0, W, 8))
    draw_text(s, 'MPU-6050', 1, 0, BLACK)
    draw_text(s, 'NO DATA', W - 1 - 6 * 7, 0, BLACK)
    draw_text(s, 'NO LIVE SENSOR DATA', 4, 24)
    draw_text(s, 'CHECK THE ROBOT', 19, 38)
    return s


def _ease_in_out(t):
    return t * t * (3 - 2 * t)


class MpuScreen:
    def __init__(self):
        self._req = False                 # set by trigger() (called from the web-server thread)
        self._t_start = None
        self._t_end = None

    def trigger(self):
        self._req = True

    def cancel(self):
        self._req = False
        self._t_start = None

    @property
    def active(self):
        return self._req or self._t_start is not None

    def frame(self, now, base, data_fn):
        """Returns the surface to show: the values page while active, otherwise 'base' (the eyes).
        data_fn() must return the live snapshot dict, or None when there is no live data."""
        if self._req:
            self._req = False
            if self._t_start is None:
                self._t_start = now
                print('[oled] showing MPU values for %.0f s' % SHOW_S, flush=True)
            self._t_end = now + T_IN + SHOW_S + T_OUT          # asking again just extends the time
        if self._t_start is None:
            return base
        if now >= self._t_end:
            self._t_start = None
            return base
        try:
            d = data_fn()
            page = render_values(d) if d else render_no_data()
        except Exception as e:                                  # never let a drawing problem kill the eyes
            print('[oled] MPU screen error:', e, flush=True)
            self._t_start = None
            return base
        if now - self._t_start < T_IN:
            k = _ease_in_out((now - self._t_start) / T_IN)
        elif now > self._t_end - T_OUT:
            k = 1 - _ease_in_out((now - (self._t_end - T_OUT)) / T_OUT)
        else:
            return page
        out = base.copy()                                       # shutter transition over the eyes
        band = out.get_rect()
        band.height, band.centery = max(2, int(round(H * k))), H // 2
        out.fill(BLACK, band)
        out.blit(page, band.topleft, area=band)
        return out


mpu_screen = MpuScreen()                  # shared instance used by chat_eyes_stream.py


if __name__ == '__main__':
    import json, os
    os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')
    import pygame
    pygame.init()
    sample = {"time": 1797174521.786, "live": True, "age_s": 0.0, "status": "moving",
              "accel_g": {"x": 0.017, "y": -0.189, "z": 1.375, "total": 1.388},
              "gyro_dps": {"x": -0.2, "y": 2.4, "z": -0.3}, "tilt_deg": {"roll": -7.8, "pitch": -0.7},
              "shakes_detected": 4, "raw": [272, -3104, 22528, -23, 313, -33]}
    shaken = json.loads(json.dumps(sample))
    shaken.update(status='being shaken', shakes_detected=27)
    shaken['accel_g'].update(x=-1.998, y=1.62, z=-0.4, total=2.0)
    shaken['gyro_dps'].update(x=-187.6, y=250.0, z=-99.9)
    shaken['tilt_deg'].update(roll=-179.9, pitch=84.2)
    pages = [render_values(sample), render_values(shaken), render_no_data()]
    sc = 5
    sheet = pygame.Surface(((W * sc + 10) * 3 + 10, H * sc + 20)); sheet.fill((50, 50, 50))
    for i, p in enumerate(pages):
        sheet.blit(pygame.transform.scale(p, (W * sc, H * sc)), (10 + i * (W * sc + 10), 10))
    pygame.image.save(sheet, 'mpu_oled_preview.png')
    print('saved mpu_oled_preview.png')
