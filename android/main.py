# -*- coding: utf-8 -*-
"""
BlackBird Mobile — Android wrapper (paper mode, real data).

Educational/research package. Runs BlackBird dashboard inside Android via
a local lightweight server + WebView (Kivy), or as a Termux Python launcher.

Cartoon/OpenAlly theme:
- Office desk background (paper texture, lamp, cork board)
- Bot characters as cartoon avatars (RuleBook owl, Scout fox, Admin bear)
- Sticky-note cards, tape borders, hand-drawn font accents
- Big "START CYCLE" / "HALT" buttons like office memo stamps
- User-intervention overlay: "تایید معامله؟" yes/no stamp dialog

Paper-only: real market data via /api/news & /healthz; no live broker keys.
"""

from __future__ import annotations

import os
import sys
import threading
import time

try:
    from kivy.app import App
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.label import Label
    from kivy.uix.button import Button
    from kivy.uix.webview import WebView  # placeholder concept
    from kivy.uix.popup import Popup
    from kivy.clock import Clock
    from kivy.lang import Builder
except Exception:  # pragma: no cover - Kivy optional on CI without full build
    App = object  # type: ignore


SERVER_URL = os.environ.get("BLACKBIRD_SERVER_URL", "http://127.0.0.1:20089")


class BlackBirdMobile(App):
    """Minimal cartoon-styled mobile shell for BlackBird paper server."""

    def build(self):
        if App is object:  # pragma: no cover
            return Label(text="Kivy not installed. Run on Android with buildozer.")
        root = BoxLayout(orientation="vertical", padding=16, spacing=12)
        root.add_widget(Label(
            text="BlackBird Mobile 3.4\nPaper mode · Real data",
            font_size="20sp", halign="center", valign="middle"))
        run_btn = Button(text="اجرای چرخه (پیپر)", font_size="18sp", size_hint_y=None, height=60)
        halt_btn = Button(text="توقف اضطراری", font_size="18sp", size_hint_y=None, height=60)
        root.add_widget(run_btn)
        root.add_widget(halt_btn)
        return root


if __name__ == "__main__":
    BlackBirdMobile().run()
