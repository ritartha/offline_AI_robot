"""
discord_oled.py - "message sent" confirmation animation for the 128x64 OLED eyes.

When the Discord report was delivered successfully, chat_eyes_stream.py calls
    discord_oled.sent_animation.trigger()
and the main loop replaces the eye frame with this ~2.5 s animation, then the eyes come back:

    shutter opens -> Discord logo pops in -> slides left -> 3 "data packets" fly out
    -> check mark draws -> "SENT" -> shutter closes and the eyes are back

Nothing is shown when the send fails.  Only pygame is needed (no image file: the logo is embedded).
Preview without the robot:   python discord_oled.py      (writes discord_sent_preview.png)
"""
import base64, math, time

W, H = 128, 64
WHITE, BLACK = (255, 255, 255), (0, 0, 0)

# ---- timeline (seconds). Change these to make it faster / slower -----------------------------
T_SHUTTER_IN = 0.15      # a thin line opens up to the full screen
T_POP        = 0.45      # logo pops in at the centre (end time)
T_SLIDE      = 0.80      # logo slides to the left
T_DOTS       = 1.30      # three packets fly from the logo to the check circle
T_CHECK      = 1.70      # circle + check mark are drawn
T_TEXT       = 1.60      # "SENT" appears
T_HOLD_END   = 2.35      # hold, then ...
T_END        = 2.55      # ... shutter closes, eyes are back

LOGO_X, LOGO_Y, LOGO_SIZE = 34, 32, 46          # final logo position (centre) and size
CHK_X, CHK_Y, CHK_R = 96, 25, 14                # check circle

# 64x64 1-bit Discord logo (lit mascot inside a lit ring), packed 8 pixels per byte
_LOGO_B64 = "AAAAD/AAAAAAAAH//4AAAAAAD/w/8AAAAAA/AAD8AAAAAPgAAB8AAAAB4AAAB4AAAAeAAAAB4AAADwAAAADwAAAcAAAAADgAADgAAAAAHAAAcAAAAAAOAADgAAAAAAcAAcAAAAAAA4ADgAAAAAABwAMAAAAAAADABwAAAAAAAOAOAAAAAAAAcAwAACACAAAwHAAD8AfgADgYAB////wAGDgAP////gAcMAA/////AAwwAH////8ADHAA/////4AOYAD/////gAZgAf/////ABmAB/////8AGYAH/////wAbgA//////gB+AD/////+AHwAP/H/x/8APAB/4H+D/wA8AH/gfwP/ADwAf+B/Af8APgB/wH8B/wB+AH/gfwP/gHYA/+B/A/+AZgB/8P+H/wBmAP//////gGYA//////+AZwB//////4DjAP//////gMMAf8///f8Aw4A/4//j/gHBgB/4AA/8AYHAB/AAB/ADgMAB8AAHwAMA4AAgAAMABwBwAAAAAAAOADAAAAAAAAwAOAAAAAAAHAAcAAAAAAA4AA4AAAAAAHAABwAAAAAA4AADgAAAAAHAAAHAAAAAA4AAAPAAAAAPAAAAeAAAAB4AAAAeAAAAeAAAAA+AAAHwAAAAA/AAD8AAAAAA/8P/AAAAAAAf//gAAAAAAAD/AAAAA="


def _ease_out_back(t):
    c1, c3 = 1.70158, 2.70158
    return 1 + c3 * (t - 1) ** 3 + c1 * (t - 1) ** 2


def _ease_in_out(t):
    return t * t * (3 - 2 * t)


def _lerp(a, b, t):
    return a + (b - a) * t


class SentAnimation:
    def __init__(self):
        self._req = False        # set by trigger() (called from the web-server thread)
        self._t0 = None
        self._logo = None        # 64x64 surface, built on first use
        self._font = None

    # -- public ---------------------------------------------------------------------------------
    def trigger(self):
        """Start the animation (safe to call from any thread)."""
        self._req = True

    @property
    def active(self):
        return self._req or self._t0 is not None

    def frame(self, now, base):
        """Returns the surface to show: the animation while it runs, otherwise 'base' (the eyes)."""
        if self._req:
            self._req, self._t0 = False, now
            print('[discord] OLED: sent animation started', flush=True)
        if self._t0 is None:
            return base
        t = now - self._t0
        if t >= T_END:
            self._t0 = None
            return base
        try:
            scene = self._scene(t)
        except Exception as e:                     # never let a drawing problem kill the eyes
            print('[discord] OLED animation error:', e, flush=True)
            self._t0 = None
            return base
        out = base.copy()                          # shutter: scene is visible only inside a centre band
        if t < T_SHUTTER_IN:
            k = _ease_in_out(t / T_SHUTTER_IN)
        elif t > T_HOLD_END:
            k = 1 - _ease_in_out((t - T_HOLD_END) / (T_END - T_HOLD_END))
        else:
            k = 1.0
        bh = max(2, int(round(H * k)))
        band = out.get_rect()
        band.height, band.centery = bh, H // 2
        out.fill(BLACK, band)                       # black bar over the eyes ...
        import pygame
        out.blit(scene, band.topleft, area=band)    # ... with the animation drawn in it
        if out.get_size() != base.get_size():
            out = pygame.transform.scale(out, base.get_size())
        return out

    # -- drawing --------------------------------------------------------------------------------
    def _load(self):
        import pygame
        raw = base64.b64decode(_LOGO_B64)
        s = pygame.Surface((64, 64))
        s.fill(BLACK)
        for y in range(64):
            for xb in range(8):
                byte = raw[y * 8 + xb]
                for k in range(8):
                    if byte & (0x80 >> k):
                        s.set_at((xb * 8 + k, y), WHITE)
        self._logo = s
        try:
            if not pygame.font.get_init():
                pygame.font.init()
            self._font = pygame.font.Font(None, 22)
        except Exception:
            self._font = None

    @staticmethod
    def _crisp(surf):
        """Hard black/white (no grey edges) so scaled shapes stay sharp on the 1-bit OLED."""
        import pygame
        try:
            flat = pygame.Surface(surf.get_size())          # plain RGB copy (font surfaces are palettised
            flat.fill(BLACK)                                #  with a colour key, which masks can't read)
            flat.blit(surf, (0, 0))
            surf = flat
            m = pygame.mask.from_threshold(surf, WHITE, (127, 127, 127, 255))
            return m.to_surface(setcolor=WHITE, unsetcolor=BLACK)
        except Exception:
            return surf

    def _blit_logo(self, scene, cx, cy, size):
        import pygame
        size = max(2, int(round(size)))
        img = self._crisp(pygame.transform.smoothscale(self._logo, (size, size)))
        img.set_colorkey(BLACK)
        scene.blit(img, (int(round(cx - size / 2)), int(round(cy - size / 2))))

    def _scene(self, t):
        import pygame
        if self._logo is None:
            self._load()
        scene = pygame.Surface((W, H))
        scene.fill(BLACK)

        # logo: pop-in at the centre, then slide to the left
        if t >= T_SHUTTER_IN:
            if t < T_POP:
                p = (t - T_SHUTTER_IN) / (T_POP - T_SHUTTER_IN)
                self._blit_logo(scene, W / 2, H / 2, LOGO_SIZE * 1.1 * max(0.0, _ease_out_back(p)))
            else:
                s = _ease_in_out(min(1.0, (t - T_POP) / (T_SLIDE - T_POP)))
                self._blit_logo(scene, _lerp(W / 2, LOGO_X, s), LOGO_Y, _lerp(LOGO_SIZE * 1.1, LOGO_SIZE, s))

        # three packets flying from the logo to the check circle
        if T_SLIDE <= t < T_DOTS + 0.1:
            x0, y0 = LOGO_X + LOGO_SIZE // 2 + 3, LOGO_Y
            x1, y1 = CHK_X, CHK_Y
            for i in range(3):
                p = (t - T_SLIDE - i * 0.09) / 0.32
                if 0 <= p <= 1:
                    e = _ease_in_out(p)
                    x, y = _lerp(x0, x1, e), _lerp(y0, y1, e) - math.sin(e * math.pi) * 5
                    pygame.draw.circle(scene, WHITE, (int(x), int(y)), 3 - (1 if p > 0.8 else 0))

        # circle drawn as a growing arc, then the check mark
        if t >= T_DOTS - 0.05:
            p = min(1.0, (t - (T_DOTS - 0.05)) / (T_CHECK - T_DOTS - 0.05 + 0.2))
            n = int(120 * p)
            for i in range(n + 1):
                a = -math.pi / 2 + 2 * math.pi * i / 120
                pygame.draw.circle(scene, WHITE, (int(round(CHK_X + CHK_R * math.cos(a))),
                                                  int(round(CHK_Y + CHK_R * math.sin(a)))), 1)
            q = (t - (T_DOTS + 0.1)) / (T_CHECK - T_DOTS - 0.1)
            if q > 0:
                q = min(1.0, q)
                pts = [(CHK_X - 6, CHK_Y + 1), (CHK_X - 2, CHK_Y + 5), (CHK_X + 6, CHK_Y - 4)]
                d1 = math.dist(pts[0], pts[1]); d2 = math.dist(pts[1], pts[2])
                run = q * (d1 + d2)
                seg = [pts[0]]
                if run <= d1:
                    f = run / d1
                    seg.append((_lerp(pts[0][0], pts[1][0], f), _lerp(pts[0][1], pts[1][1], f)))
                else:
                    f = (run - d1) / d2
                    seg += [pts[1], (_lerp(pts[1][0], pts[2][0], f), _lerp(pts[1][1], pts[2][1], f))]
                pygame.draw.lines(scene, WHITE, False, [(int(x), int(y)) for x, y in seg], 3)

        # "SENT"
        if t >= T_TEXT and self._font is not None:
            txt = self._crisp(self._font.render('SENT', False, WHITE))
            txt.set_colorkey(BLACK)
            scene.blit(txt, (CHK_X - txt.get_width() // 2, 47))
        return scene


sent_animation = SentAnimation()          # shared instance used by chat_eyes_stream.py


if __name__ == '__main__':
    # Preview: renders frames over a dummy "eyes" background and saves a contact sheet.
    import os
    os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')
    import pygame
    pygame.init()
    eyes = pygame.Surface((W, H)); eyes.fill(BLACK)
    pygame.draw.rect(eyes, WHITE, (22, 14, 30, 36), border_radius=8)
    pygame.draw.rect(eyes, WHITE, (76, 14, 30, 36), border_radius=8)
    anim = SentAnimation(); anim.trigger()
    times = [0.07, 0.3, 0.6, 1.0, 1.2, 1.5, 1.8, 2.2, 2.45]
    sheet = pygame.Surface((W * 3 * 3 + 8, H * 3 * 3 + 8)); sheet.fill((40, 40, 40))
    t0 = 1000.0
    anim.frame(t0, eyes)                                     # starts the clock
    for i, tt in enumerate(times):
        f = pygame.transform.scale(anim.frame(t0 + tt, eyes), (W * 3, H * 3))
        sheet.blit(f, (4 + (i % 3) * (W * 3 + 0), 4 + (i // 3) * (H * 3)))
    pygame.image.save(sheet, 'discord_sent_preview.png')
    print('saved discord_sent_preview.png')
