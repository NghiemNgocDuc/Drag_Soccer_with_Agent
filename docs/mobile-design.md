# Mobile interface

The phone interface uses the existing blue, navy and ice-blue palette with a
more distinct content hierarchy. `static/css/mobile.css` owns the shared phone
layout; `frontend-social.css` owns the friend cards.

- The header stays on one row. Its expandable navigation has a bounded scroll
  area and retains keyboard/Escape behavior.
- Five labeled destinations sit in a bottom dock at widths up to 700px. Safe
  area spacing and page padding keep the last actions reachable. The dock is
  hidden on game pages, in embeds and while a text field is focused.
- The play hub leads with a blue match panel, a large play action and the
  existing SVG pitch. Other hubs use icon tiles and rounded destination cards.
- Friend cards use initial avatars, text presence, Chat/Invite actions and
  secondary controls. Long names wrap. Empty chat no longer occupies most of
  a phone screen, and selecting a friend brings the chat into view.
- Sign-in gets a contained form surface. Customization's sticky save controls
  sit above the dock. Feedback moves into page flow on phones.

## Motion and research

The implementation follows [web.dev's animation guidance](https://web.dev/articles/animations-guide):
entrances and press feedback use transforms/opacity, without a decorative
JavaScript frame loop. Existing one-time entrance observers now include the
play-hub artwork. New friend cards enter once; ordinary background refreshes
do not replay the entrance. Menu motion takes 220ms and touch feedback 160ms.

The five-destination dock adapts the compact-screen pattern in
[Android's adaptive navigation guidance](https://developer.android.com/develop/adaptive-apps/guides/build-adaptive-navigation)
to native web links. It is not shown over the match controls.

The saved Motion preference and [prefers-reduced-motion](https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/%40media/prefers-reduced-motion)
disable decorative movement. Inputs remain available during transitions.
No images, remote fonts or framework dependencies were added.

The UI/UX Pro Max skill's accessibility, touch and responsive-layout checklist
was applied. Its installed CLI entry was a dangling path, so design decisions
used the available guidance and the primary web references above.

## Verification

`python tools/browser/verify_mobile_design.py` starts an isolated loopback app
and checks 320, 375 and 430px phones, 844px landscape and 1280px desktop. It
checks page overflow, dock clearance, target sizes, keyboard navigation,
motion preferences, login and gameplay exclusions. The companion
`verify_player_lists.py` tests the friend and roster mutations against local
storage. Reports and full-page captures go to temporary directories. Chat
reads use fixtures; no real invitations or messages are sent.

These are Chromium viewport checks, not measurements on a physical phone.

Validation completed: 283 checks in the full mobile sweep; 70 in the focused
clubhouse follow-up after fixing empty-card sizing; 89 shared frontend checks;
34 player-list checks; 51 social checks; and 69 motion checks. No uncaught
browser exceptions or whitespace errors remained.

Review captures use synthetic local accounts: [Play](previews/mobile/play-375.png),
[Friends](previews/mobile/friends-375.png), and [Sign in](previews/mobile/login-375.png).
The long nickname in the friends capture exercises wrapping. Full-page captures
show the fixed dock at its initial viewport position.
