"""Grill-Anzeige als Plugin fuer das MX-5-Dash (Dash 2, Plugin-System siehe dort).

Zeigt dasselbe wie das Tk-Fenster von bbq.py, aber als Screen im Dash: beide Fuehler, Tippen auf eine Karte
setzt das Ziel, dazu "Thermometer koppeln" (ohne BBQ_MAC) und der Code beim Koppeln eines Rechners. Kein eigener
Knopf (BUTTON = False): Das Dash zeigt den Screen von selbst, solange bbq.py etwas zu zeigen hat (wants_screen).

Daten kommen von bbq.py ueber den lokalen Unix-Socket bbq.sock neben diesem Skript (JSON-Zeile alle 0,5 s, siehe
bbq.ui_state); Befehle zurueck: "p1 80", "mac <Adresse>". Auf dem Pi: plugins/bbq ist ein Symlink auf den
bbq-Checkout, bbq.py laeuft mit BBQ_WINDOW=0 (siehe README).

Lokal ansehen (ohne Dash und ohne Thermometer, mit Demo-Gateway):
    venv/bin/python mx5_plugin.py              BBQ_DEMO=probes|code|pairing|cycle, BBQ_SIZE=1024x600
Selbsttest: BBQ_SELFTEST=1 venv/bin/python mx5_plugin.py
"""
import json
import os
import socket
import sys
import threading
import time

from kivy.event import EventDispatcher
from kivy.core.image import Image as CoreImage
from kivy.graphics import (Color, Ellipse, PopMatrix, PushMatrix, Rectangle, Rotate, RoundedRectangle, StencilPop,
                           StencilPush, StencilUnUse, StencilUse)
from kivy.graphics.texture import Texture
from kivy.metrics import sp
from kivy.properties import NumericProperty
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.label import Label
from kivy.uix.screenmanager import Screen
from kivy.uix.widget import Widget

TITLE = "Grill"
BUTTON = False
HERE = os.path.dirname(os.path.realpath(__file__))  # realpath: plugins/bbq ist ein Symlink auf den Checkout
SOCK = os.environ.get("BBQ_UI_SOCK", os.path.join(HERE, "bbq.sock"))
STALE_S = 2.0  # bbq.py schickt alle 0,5 s; laenger still = Gateway weg
NO_PROBE = 0x7FFF  # Fuehler ab
BASE_W, BASE_H = 1920, 1080  # Designgroesse, alles skaliert mit dash2_gui.UI.s

# Farben wie im MX-5-Dash
BG = (0.03, 0.03, 0.04, 1)
CARD_BG = (0.08, 0.09, 0.11, 1)
TEXT = (0.91, 0.92, 0.96, 1)
TEXT_DIM = (0.4, 0.42, 0.47, 1)
GREEN = (0.18, 0.8, 0.32, 1)
BAR_COLORS = ((0.22, 0.53, 0.9, 1), (0.965, 0.455, 0, 1))  # P1 blau, P2 orange wie in der Android-App
# Schatten in den Karten wie in der Android-App: Zange (P1) / Gabel (P2), 8 %, gedreht, oben/unten angeschnitten
SHADOWS = (("tongs.png", 0.42, -18), ("fork.png", 0.58, 18))  # Bild, Mitte in Kartenbreite, Grad (+ = rechts herum)
SHADOW_ALPHA, SHADOW_HEIGHT = 0.08, 1.2


class Link:
    """Haelt den neuesten Zustand von bbq.py; verbindet nach Abbruch alle 2 s neu."""

    def __init__(self, path=SOCK, start=True):
        self.path, self.state, self.received, self._sock = path, None, None, None
        self._lock = threading.Lock()
        if start:
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.connect(self.path)
                    self._sock = s
                    for line in s.makefile("rb"):
                        self.receive(line)
            except OSError:
                pass
            self._sock = None
            time.sleep(2)

    def receive(self, line, now=None):
        try:
            st = json.loads(line)
        except ValueError:
            return
        if isinstance(st, dict):
            with self._lock:
                self.state, self.received = st, time.monotonic() if now is None else now

    def latest(self, now=None):
        """Zustand von bbq.py oder None (noch nichts oder zu alt)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            st, received = self.state, self.received
        return st if st is not None and now - received < STALE_S else None

    def send(self, text):
        s = self._sock
        if s:
            try:
                s.sendall(f"{text}\n".encode())
            except OSError:
                pass


_link = None


def wants_screen():
    st = _link.latest() if _link else None
    return bool(st and st.get("show"))


def temp_text(t):
    return "–" if t is None or t >= NO_PROBE else str(t)


def clamp_target(t):
    return max(1, min(249, t))  # 0xFA heisst beim Thermometer "nicht aendern"


def _apply(widget, base, s):
    for key, value in base.items():
        if key == "font_size":
            value = sp(value) * s
        elif isinstance(value, (tuple, list)):
            value = [v * s for v in value]
        else:
            value = value * s
        setattr(widget, key, value)


def mask_texture(path):
    """PNG (schwarz auf transparent) als weisse Maske: Kivy multipliziert mit Color, faerbt also nicht ein."""
    src = CoreImage(path).texture
    px = bytearray(src.pixels)
    px[0::4] = px[1::4] = px[2::4] = b"\xff" * (len(px) // 4)
    tex = Texture.create(size=src.size, colorfmt="rgba")
    tex.blit_buffer(bytes(px), colorfmt="rgba", bufferfmt="ubyte")
    tex.flip_vertical()
    return tex


class TargetBar(Widget):
    """Fortschritt Ist/Ziel wie LinearProgressIndicator (Material 3): Balken, Luecke, Spur, Punkt am Ende."""

    def __init__(self, color, screen, **kw):
        super().__init__(**kw)
        self.f, self.screen = 0.0, screen
        with self.canvas:
            Color(*TEXT[:3], 0.15)
            self.track = RoundedRectangle()
            Color(*color)
            self.fill = RoundedRectangle()
            self.dot = Ellipse()
        self.bind(pos=self.draw, size=self.draw)
        screen.bind(s=self.draw)

    def set(self, f):
        if f != self.f:
            self.f = f
            self.draw()

    def draw(self, *_):
        h = 12 * self.screen.s
        x, y, w = self.x, self.center_y - h / 2, self.width
        fw = w * self.f
        tx = x + fw + (h if 0 < self.f < 1 else 0)
        self.fill.pos, self.fill.size, self.fill.radius = (x, y), (fw, h), [h / 2]
        self.track.pos, self.track.size, self.track.radius = (tx, y), (max(0, x + w - tx), h), [h / 2]
        self.dot.pos, self.dot.size = (x + w - h, y), (h, h)


def target_fraction(p, t):
    return 0.0 if p is None or p >= NO_PROBE or not t else max(0.0, min(1.0, p / t))


class _Scale(EventDispatcher):
    s = NumericProperty(1.0)


def ui_scale():
    """Skalenfaktor des laufenden Dash 2 (dash2_gui.UI); Dash 1 hat kein dash2_gui -> fest 1,0."""
    try:
        from dash2_gui import UI
    except ImportError:
        return _Scale()
    return UI


class Card(ButtonBehavior, BoxLayout):
    pass


class GrillScreen(Screen):
    s = NumericProperty(1.0)

    def __init__(self, link, on_back, **kw):
        super().__init__(**kw)
        self.link, self._scaled = link, []
        self.edit = None  # (Fuehler 0/1, Wert) waehrend der Zieleingabe
        ui = ui_scale()
        self.s = ui.s
        ui.bind(s=self.setter("s"))
        self.bind(s=lambda *_: [_apply(w, b, self.s) for w, b in self._scaled])
        self._bg(self, BG)

        page = self.sc(BoxLayout(orientation="vertical"), padding=24, spacing=20)
        self.add_widget(page)
        head = self.sc(BoxLayout(size_hint_y=None), height=90, spacing=20)
        head.add_widget(self.lbl("BBQ Temperatur", 40, TEXT_DIM, bold=True, halign="left", size_hint_x=0.3))
        self.status = self.lbl("", 34, TEXT_DIM, halign="right")
        head.add_widget(self.status)
        head.add_widget(self.button("Schließen", 34, lambda: on_back(), size_hint_x=None, width=280))
        page.add_widget(head)

        self.body = FloatLayout()
        page.add_widget(self.body)
        self.main = self.sc(BoxLayout(), spacing=24)
        self.cards, self.bars = [], []
        for i in range(2):
            card = self.sc(Card(orientation="vertical"), padding=(36, 20))
            self._bg(card, CARD_BG, 14)
            self._shadow(card, *SHADOWS[i])
            card.add_widget(self.lbl(f"TEMP P{i + 1}", 44, TEXT_DIM, bold=True, halign="left", size_hint_y=0.12))
            ist = self.lbl("–", 360, TEXT, bold=True, markup=True)
            bar = self.sc(TargetBar(BAR_COLORS[i], self, size_hint_y=None), height=40)
            ziel = self.lbl("", 70, TEXT_DIM, bold=True, size_hint_y=0.2)
            for w in (ist, bar, ziel):
                card.add_widget(w)
            card.bind(on_release=lambda _c, n=i: self.open_editor(n))
            self.main.add_widget(card)
            self.cards.append((ist, ziel))
            self.bars.append(bar)
        self._overlay(self.main, True)
        self._last_probes = None

        # Zieleingabe: per Touch ohne Tastatur, also Stufen
        self.editor = self.sc(BoxLayout(orientation="vertical"), padding=(200, 10), spacing=24)
        self._bg(self.editor, BG)
        self.edit_title = self.lbl("", 60, TEXT_DIM, bold=True, size_hint_y=0.15)
        self.edit_value = self.lbl("", 300, TEXT, bold=True)
        steps = self.sc(BoxLayout(size_hint_y=None), height=170, spacing=24)
        for d in (-10, -1, 1, 10):
            steps.add_widget(self.button(f"{d:+d}".replace("-", "−"), 80, lambda d=d: self.step(d)))
        ok_row = self.sc(BoxLayout(size_hint_y=None), height=150, spacing=24)
        ok_row.add_widget(self.button("Abbrechen", 60, self.close_editor))
        self.edit_ok = self.button("Setzen", 60, self.apply_target, color=GREEN)
        ok_row.add_widget(self.edit_ok)
        self.edit_hint = self.lbl("", 36, TEXT_DIM, size_hint_y=0.1)
        for w in (self.edit_title, self.edit_value, steps, ok_row, self.edit_hint):
            self.editor.add_widget(w)

        # Thermometer koppeln (bbq.py ohne BBQ_MAC)
        self.pairview = self.sc(BoxLayout(orientation="vertical"), padding=(120, 10), spacing=16)
        self._bg(self.pairview, BG)
        self.pairview.add_widget(self.lbl("Thermometer koppeln", 64, TEXT, bold=True, size_hint_y=None, height=100))
        self.pairview.add_widget(self.lbl("Thermometer einschalten und in die Nähe stellen.\n"
                                          "Ist es mit einem Handy verbunden, dort trennen.", 34, TEXT_DIM,
                                          size_hint_y=None, height=110))
        self.found = self.sc(BoxLayout(orientation="vertical", size_hint_y=None), spacing=16)
        self.found.bind(minimum_height=self.found.setter("height"))
        self.pairview.add_widget(self.found)
        self.pairview.add_widget(Widget())
        self.pair_status = self.lbl("", 34, TEXT_DIM, size_hint_y=None, height=60)
        self.pairview.add_widget(self.pair_status)
        self.pair_buttons = {}  # Adresse -> Button

        # Rechner koppeln: Code gross, danach kurz "Gekoppelt"
        self.codeview = self.sc(BoxLayout(orientation="vertical"), padding=(40, 20))
        self._bg(self.codeview, BG)
        self.code_head = self.lbl("", 64, TEXT, bold=True, size_hint_y=0.18)
        self.code_big = self.lbl("", 300, TEXT, bold=True)
        self.code_id = self.lbl("", 56, TEXT, bold=True, size_hint_y=0.14)
        self.code_foot = self.lbl("", 36, TEXT_DIM, size_hint_y=0.14)
        for w in (self.code_head, self.code_big, self.code_id, self.code_foot):
            self.codeview.add_widget(w)

    # --- Bausteine ---

    def sc(self, widget, **base):
        """Groessen bei 1920x1080 (font_size in sp), gehalten mit dem Faktor s."""
        self._scaled.append((widget, base))
        _apply(widget, base, self.s)
        return widget

    def lbl(self, text, font, color=TEXT, halign="center", **kw):
        sized = {k: kw.pop(k) for k in ("height", "width") if k in kw}
        w = Label(text=text, color=color, halign=halign, valign="middle", **kw)
        w.bind(size=lambda l, v: setattr(l, "text_size", v))
        return self.sc(w, font_size=font, **sized)

    def button(self, text, font, action, color=TEXT, **kw):
        sized = {k: kw.pop(k) for k in ("height", "width") if k in kw}
        b = Button(text=text, bold=True, color=color, background_normal="", background_color=CARD_BG, **kw)
        b.bind(on_release=lambda *_: action())
        return self.sc(b, font_size=font, **sized)

    def _bg(self, widget, color, radius=0):
        with widget.canvas.before:
            Color(*color)
            rect = RoundedRectangle()

        def place(*_):
            rect.pos, rect.size, rect.radius = widget.pos, widget.size, [radius * self.s]
        widget.bind(pos=place, size=place)
        self.bind(s=place)

    def _shadow(self, card, image, x, angle):
        """Zange/Gabel blass hinter dem Karteninhalt, auf die abgerundete Karte beschnitten."""
        tex = mask_texture(os.path.join(HERE, "assets", image))
        with card.canvas.before:
            StencilPush()
            clip = RoundedRectangle()
            StencilUse()
            Color(*TEXT[:3], SHADOW_ALPHA)
            PushMatrix()
            rot = Rotate(angle=-angle)  # Kivy dreht gegen den Uhrzeigersinn
            img = Rectangle(texture=tex)
            PopMatrix()
            StencilUnUse()
            unclip = RoundedRectangle()
            StencilPop()

        def place(*_):
            for r in (clip, unclip):
                r.pos, r.size, r.radius = card.pos, card.size, [14 * self.s]
            h = card.height * SHADOW_HEIGHT
            w = h * tex.width / tex.height
            cx, cy = card.x + card.width * x, card.center_y
            img.pos, img.size, rot.origin = (cx - w / 2, cy - h / 2), (w, h), (cx, cy)
        card.bind(pos=place, size=place)
        self.bind(s=place)

    def _overlay(self, widget, on):
        if on and widget.parent is None:
            widget.pos_hint = {"x": 0, "y": 0}  # FloatLayout: sonst bei (0, 0) im Fenster statt im Body
            self.body.add_widget(widget)
        elif not on and widget.parent is not None:
            self.body.remove_widget(widget)

    # --- Zieleingabe ---

    def open_editor(self, n):
        st = self.link.latest()
        probes = st and st.get("probes")
        t = probes[n + 2] if probes else 0
        self.edit = (n, clamp_target(t) if t else 75)
        self._overlay(self.editor, True)
        self.refresh()

    def step(self, d):
        if self.edit:
            self.edit = (self.edit[0], clamp_target(self.edit[1] + d))
            self.refresh()

    def apply_target(self):
        if self.edit:
            self.link.send(f"p{self.edit[0] + 1} {self.edit[1]}")
        self.close_editor()

    def close_editor(self):
        self.edit = None
        self._overlay(self.editor, False)

    # --- Anzeige ---

    def refresh(self, dt=None):
        st = self.link.latest() or {}
        self.status.text = "" if st else "Grill-Gateway (bbq.py) antwortet nicht"
        probes = st.get("probes")
        if (probes, self.s) != self._last_probes:  # s: Groesse von "°C" im Markup haengt daran
            self._last_probes = (probes, self.s)
            for i, (ist, ziel) in enumerate(self.cards):
                p, t = (probes[i], probes[i + 2]) if probes else (None, None)
                unit = "" if temp_text(p) == "–" else f"[size={int(sp(120) * self.s)}]°C[/size]"
                ist.text = temp_text(p) + unit
                ist.color = GREEN if t and p is not None and t <= p < NO_PROBE else TEXT
                ziel.text = f"Ziel {t} °C" if t else "kein Ziel" if probes else ""
                self.bars[i].set(target_fraction(p, t))

        code, paired, pairing = st.get("code"), st.get("paired"), st.get("pairing")
        if code:
            self.code_head.text, self.code_head.color = f"Kopplung mit „{code['name']}“", TEXT
            self.code_big.text, self.code_big.color = f"{code['code'][:3]} {code['code'][3:]}", TEXT
            self.code_id.text = f"Pi-Kennung {code['id'][:4]} {code['id'][4:8]}"
            self.code_foot.text = (f"Kennung muss in der BBQ-App gleich sein, dann dort den Code eingeben"
                                   f" · noch {code['left']} s")
        elif paired:
            self.code_head.text, self.code_head.color = "Gekoppelt", GREEN
            self.code_big.text, self.code_big.color = "OK", GREEN
            self.code_id.text, self.code_foot.text = paired, ""
        if pairing is not None:
            self._show_candidates(pairing)
        if code or paired or pairing is not None:
            self.close_editor()
        self._overlay(self.pairview, pairing is not None and not (code or paired))
        self._overlay(self.codeview, bool(code or paired))

        if self.edit:
            n, v = self.edit
            self.edit_title.text = f"Ziel P{n + 1}"
            self.edit_value.text = f"{v} °C"
            self.edit_ok.disabled = not st.get("ble")
            self.edit_hint.text = "" if st.get("ble") else "Thermometer nicht verbunden"

    def _show_candidates(self, found):
        if [c[0] for c in found] != list(self.pair_buttons):
            self.found.clear_widgets()
            dropped = set(self.pair_buttons.values())
            self._scaled = [(w, b) for w, b in self._scaled if w not in dropped]
            self.pair_buttons = {}
            for addr, *_ in found:
                b = self.button("", 44, lambda a=addr: self.link.send(f"mac {a}"), size_hint_y=None, height=130)
                self.found.add_widget(b)
                self.pair_buttons[addr] = b
        for addr, name, rssi in found:
            self.pair_buttons[addr].text = f"{name}   {addr}   {rssi} dBm"
        self.pair_status.text = "Antippen zum Koppeln" if found else "Suche …"


def create_screen(name, on_back):
    global _link
    _link = _link or Link()
    return GrillScreen(_link, on_back, name=name)


def selftest():
    global _link
    l = Link(start=False)
    assert l.latest(now=0) is None
    l.receive(b"kaputt\n", now=1)
    l.receive(b'{"show": true, "probes": [80, 32767, 75, 0], "ble": true}\n', now=10)
    assert l.latest(now=11)["probes"] == [80, 32767, 75, 0] and l.latest(now=10 + STALE_S) is None
    _link = None
    assert not wants_screen()
    _link = Link(start=False)
    _link.receive(b'{"show": true}', )
    assert wants_screen()
    _link.receive(b'{"show": false}')
    assert not wants_screen()
    assert temp_text(None) == temp_text(NO_PROBE) == "–" and temp_text(81) == "81"
    assert clamp_target(0) == 1 and clamp_target(300) == 249 and clamp_target(80) == 80
    assert target_fraction(40, 80) == 0.5 and target_fraction(90, 80) == 1.0 and target_fraction(40, 0) == 0.0
    assert target_fraction(NO_PROBE, 80) == 0.0 and target_fraction(None, None) == 0.0

    sent = []
    _link.send = sent.append
    sys.modules.pop("dash2_gui", None)
    assert GrillScreen(_link, lambda: None).s == 1.0  # Dash 1: kein dash2_gui
    ui = _Scale()
    sys.modules["dash2_gui"] = type(sys)("dash2_gui")
    sys.modules["dash2_gui"].UI = ui
    scr = GrillScreen(_link, lambda: sent.append("back"), name="t")
    ui.s = 1024 / 1920  # Dash 2 im 7"-Fenster
    assert scr.s == ui.s and abs(scr.status.font_size - sp(34) * 1024 / 1920) < 1e-6
    _link.receive(b'{"show": true, "probes": [80, 32767, 75, 0], "ble": true}')
    scr.refresh()
    assert scr.cards[0][0].text.startswith("80[size=") and list(scr.cards[0][0].color) == list(GREEN)  # 80 >= Ziel 75
    assert scr.cards[1][0].text == "–" and scr.cards[1][1].text == "kein Ziel" and scr.status.text == ""
    assert scr.bars[0].f == 1.0 and scr.bars[1].f == 0.0
    scr.open_editor(1)
    assert scr.edit == (1, 75) and scr.editor.parent is scr.body
    scr.step(10), scr.step(-1), scr.apply_target()
    assert sent == ["p2 84"] and scr.editor.parent is None
    scr.open_editor(0)
    assert scr.edit == (0, 75)
    _link.receive(b'{"show": true, "probes": null, "ble": false, "pairing": [["AA:BB", "Day_BBQ", -60]]}')
    scr.refresh()  # Kopplungsdialog schliesst die Eingabe
    assert scr.edit is None and scr.pairview.parent is scr.body and scr.pair_status.text == "Antippen zum Koppeln"
    scr.pair_buttons["AA:BB"].dispatch("on_release")
    assert sent[-1] == "mac AA:BB" and scr.cards[0][0].text == "–"
    _link.receive(b'{"show": true, "code": {"code": "123456", "name": "Laptop", "id": "ABCDEF01", "left": 30},'
                  b' "pairing": null}')
    scr.refresh()
    assert scr.codeview.parent and scr.pairview.parent is None and scr.code_big.text == "123 456"
    _link.receive(b'{"show": true, "paired": "Laptop"}')
    scr.refresh()
    assert scr.code_big.text == "OK" and scr.code_id.text == "Laptop"
    _link.state = None
    scr.refresh()
    assert scr.codeview.parent is None and "antwortet nicht" in scr.status.text
    ui.s = 1.0
    assert scr.s == 1.0 and scr.status.font_size == sp(34)
    del sys.modules["dash2_gui"]
    print("mx5_plugin selftest ok")


def demo_gateway(path, mode):
    """Spielt bbq.py nach (Socket wie bbq.sock), nur fuers lokale Ansehen."""
    targets = [75, 0]

    def state(t):
        phase = mode if mode != "cycle" else ("probes", "code", "pairing")[int(t / 8) % 3]
        st = {"show": True, "ble": True, "probes": None, "pairing": None, "code": None, "paired": None}
        if phase == "probes":
            st["probes"] = [min(95, 40 + int(t * 2)), NO_PROBE if int(t) % 20 < 10 else 112, *targets]
        elif phase == "code":
            st["code"] = {"code": "482913", "name": "manunb", "id": "3FA2C019", "left": 120 - int(t) % 120}
        else:
            st["pairing"] = [["F4:5E:AB:92:63:B9", "Day_BBQ", -58], ["C0:11:22:33:44:55", "Day_BQQ", -81]]
        return st

    def serve(conn):
        f, t0 = conn.makefile("rb"), time.monotonic()

        def read():
            for line in f:
                cmd = line.decode().split()
                if len(cmd) == 2 and cmd[0] in ("p1", "p2"):
                    targets[int(cmd[0][1]) - 1] = int(cmd[1])
                print("Demo-Gateway bekam:", line.decode().strip(), flush=True)
        threading.Thread(target=read, daemon=True).start()
        try:
            while True:
                conn.sendall((json.dumps(state(time.monotonic() - t0)) + "\n").encode())
                time.sleep(0.5)
        except OSError:
            pass

    if os.path.exists(path):
        os.unlink(path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen()
    threading.Thread(target=lambda: [threading.Thread(target=serve, args=(srv.accept()[0],), daemon=True).start()
                                     for _ in iter(int, 1)], daemon=True).start()


if __name__ == "__main__" and os.environ.get("BBQ_SELFTEST"):
    selftest()
elif __name__ == "__main__":
    import tempfile
    from kivy.app import App
    from kivy.clock import Clock
    from kivy.core.window import Window
    from kivy.uix.screenmanager import ScreenManager

    SOCK = os.path.join(tempfile.mkdtemp(), "bbq.sock")
    demo_gateway(SOCK, os.environ.get("BBQ_DEMO", "cycle"))
    _link = Link(SOCK)
    Window.size = tuple(int(v) for v in os.environ.get("BBQ_SIZE", "1920x1080").split("x"))
    # Ersatz fuer dash2_gui.UI: skaliert wie Dash 2 mit dem Fenster
    sys.modules["dash2_gui"] = type(sys)("dash2_gui")
    sys.modules["dash2_gui"].UI = _ui = _Scale()
    Window.bind(size=lambda _w, v: setattr(_ui, "s", min(v[0] / BASE_W, v[1] / BASE_H)))
    _ui.s = min(Window.width / BASE_W, Window.height / BASE_H)

    class Preview(App):
        def build(self):
            sm = ScreenManager()
            scr = create_screen("plugin:bbq", self.stop)
            sm.add_widget(scr)
            Clock.schedule_interval(scr.refresh, 1 / 30)
            shot = os.environ.get("BBQ_SHOT")  # Bild speichern und beenden (Entwicklung)
            if os.environ.get("BBQ_EDIT"):  # Zieleingabe P1 gleich offen
                Clock.schedule_once(lambda dt: scr.open_editor(0), 1.5)
            if shot:
                Clock.schedule_once(lambda dt: (Window.screenshot(shot), self.stop()), 2.5)
            return sm

    Preview().run()
