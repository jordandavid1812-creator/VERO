---
name: vero-ui
description: Vero's visual design system ("night sky": dark navy, blue-violet glow, glass surfaces, the particle orb). Use before adding or restyling any screen, panel, button, card, loader or icon in nova/frontend, so new UI matches the rest of the app and keeps its security and accessibility rules.
---

# Vero UI design system

Vero looks like a calm night sky: deep navy, soft blue-violet light, frosted-glass
surfaces, and one living element, the orb. Everything else stays quiet so the
conversation is the focus.

## Where things live

| What | File |
|---|---|
| Tokens, surfaces, loaders, markdown styles | `frontend/app/globals.css` |
| The animated particle orb (canvas) | `frontend/components/Orb.tsx` |
| Line icons (inline SVG) | `frontend/components/Icons.tsx` |
| App shell: sidebar, header, empty state, messages, composer | `frontend/components/ChatShell.tsx` |
| Favicon / app icons | `frontend/app/favicon.ico`, `app/icon.png`, `app/apple-icon.png` |
| Logo mark (white on transparent) | `frontend/public/vero-mark.png` |

The owner's own logo (the V with a four-point star) is the brand. Don't redraw it
or swap it for another mark.

## Rules

1. **Dark-first.** `<html class="dark">` is fixed. The `dark:` variant is bound to that
   class. The zinc greys are re-tinted toward navy in `@theme`, so `zinc-*` and `dark:`
   classes already match. Don't add a light theme without a theme switch.
2. **Use the named classes, not one-off colours:**
   - `vero-primary`: the one main action per view (gradient, glow).
   - `vero-chip`: small secondary actions and toggles. It styles `aria-pressed="true"`.
   - `vero-card`: clickable cards that lift on hover.
   - `glass`: small floating surfaces.
   - `vero-sheet` plus `vero-backdrop`: every dialog.
   - `vero-composer`: the message box.
   - `bubble-user` and `bubble-vero`: messages.
   - `orb-mini`: Vero's avatar. Set `data-live="true"` while it is working.
   - Loaders: `loader-dots`, `loader-ring`, `shimmer`.
3. **Accent colours.** Blue `#3b82f6` to violet `#7c3aed`, with cyan `#22d3ee` used
   rarely. Status colours:
   - amber: needs your attention (approvals, review badges);
   - red: errors and destructive actions;
   - emerald: privacy and trust cues.
4. **CSP: no inline styles in server-rendered markup.** Production CSP is
   `style-src 'self' 'nonce-…'`, so `style="…"` attributes are blocked. Use Tailwind
   classes, including arbitrary values like `shadow-[0_0_24px_-6px_rgba(…)]`, or CSS
   classes. Canvas drawing is fine. Images and fonts must be same-origin; never load
   them from a CDN.
5. **Motion has meaning.**
   - The orb stirs only while Vero is working.
   - Cards lift on hover.
   - New messages rise in (`vero-rise`).
   - `prefers-reduced-motion` turns animation off, and the orb draws one still frame.
     Keep that working for anything new.
   - The orb stops drawing when it is off screen.
6. **Accessibility (WCAG 2.2 AA).**
   - Icons are `aria-hidden`; the button carries the name, through visible text or
     `aria-label`.
   - Keep these names stable, because the Playwright tests and screen readers use
     them: "New chat", "Send", "Stop", "Attach files", "Settings", "Sign out",
     "Open chats", "Memory, N to review", "Temporary chat".
   - Muted text is `zinc-500` (#8089b2) or lighter on the navy background; don't go
     dimmer.
   - The focus ring is global (`:focus-visible`); don't remove outlines.
   - Touch targets are at least 36 px (the composer buttons are 40 px).
7. **Honest UI.** Don't draw controls for features that don't exist, such as a
   thumbs up and down. The mic button shows only when the server has speech to text
   (`VERO_VOICE_STT`). Trust cues must be true, for example
   "Self-hosted" (chats are stored on your server) and never "fully offline" while a
   cloud model is selected.
8. **Mobile.**
   - The sidebar becomes a drawer.
   - The header holds only the menu, the title and the model picker; the trust chip
     shows from `lg` up.
   - Test at 390 px width; nothing may push the header controls off screen.

## Layout pattern

- **Empty chat:**
  1. orb
  2. greeting by time of day plus the user's name
  3. "How can I help today?"
  4. composer, with Attach and Temporary chat chips
  5. four starter cards
  6. a one-line caution
- **Conversation:**
  - user messages: gradient bubbles on the right, with the time;
  - Vero's messages: glass bubbles on the left, with the mini orb avatar;
  - tool steps and approval cards sit above the reply;
  - under the reply: Copy, model, cost and time.

## Checking a change

1. In `nova/frontend`, run `npx tsc --noEmit -p .` and `npx eslint components app`.
2. Run `npx next build`.
3. Run `npx playwright test`, on both desktop and mobile projects. Stop anything on
   ports 3000 and 8000 first.
4. Take a screenshot and look at it. A blank orb or overflowing header is a failure
   even when the tests pass.
