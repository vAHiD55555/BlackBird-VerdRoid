# Dashboard Design Specification

Source: user-provided BlackBird.zip in the previous conversation. Re-upload if not available in the new session.

Preserve:
- BlackBird_Mobile_Dashboard.html as the design reference
- blackbird_stone_bg.jpg
- blackbird_anim.webm
- blackbird_anim_poster.jpg
- blackbird_mark.png
- blackbird_logo.jpg
- visual effects/composition and NEWS_API_CONTRACT.md where relevant

Intro choreography, target ~6 seconds:
1. Logo begins exactly at visual viewport center.
2. Logo scales down while translating to upper-left.
3. Brand text appears to the right of logo.
4. Other dashboard elements reveal progressively while logo moves.
5. End state has no overlap/jump and matches target composition.
6. Support Android/mobile safe areas, resize and reduced-motion fallback.
7. Media failure must not block app interaction.

Replace existing dashboard rather than adding an unrelated demo page. Preserve authentication and API integration. Any heartbeat must derive from real backend health/latency; never hard-code a live state or market value.
