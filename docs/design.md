# How Nadi looks and moves

The rules the page is built on. Read them before adding something a person sees. The files named here hold the
tokens and helpers; this page says how to use them.

## The design language

Look at the page before designing: run the mock in `trouble` and `calm` and read the screenshots
(`dev/mock_server.py`, `dev/shots.mjs`).

- **Ink on warm paper by day, a still indigo sky by night.** Colours come only from the tokens in
  `web/css/app.css` (`--bg`, `--card`, `--sheet`, `--ink`, `--ink-2`, `--ink-3`, `--line`, `--line-2`, `--wash`,
  `--s1`, `--s2`, `--ok`, `--watch`, `--warn`, `--crit` and their `-fill` twins, `--mood`). An element with
  `data-level` gets `--lv` (for icons and words) and `--m` (for fills). Never write a new hex colour.
- **Two typefaces.** Fraunces (`--font-serif`) for headings and for the odd italic aside; Figtree
  (`--font-sans`) for everything else. Small labels are the existing `.kicker`.
- **Shapes.** Cards are `.card` (radius `--r-card`, 20 px), small things `--r-small` (12 px), pills fully round.
  One-pixel lines in `--line`. Shadows only `--shadow` and `--shadow-sheet`.
- **Icons** are the hand-drawn line icons of `web/js/icons.js` (1.6 px stroke, round caps). A new icon is drawn
  in the same hand and added there. No emoji on the page, no icon fonts.
- **Words before numbers.** Every figure sits beside a plain sentence saying what it means. Reuse `format.js`
  (`when`, `duration`, `ago`, `bytes` and the rest) so dates and sizes read the same everywhere.
- **Levels** are always icon + word, never colour alone: `levelIcon(level)` and the words "Keep an eye",
  "Needs a look", "Act now" (`tiles.js`), and "Good news" for recoveries.
- **Small screen first.** Design at 360 to 430 px wide, then check 768 and 1280. Anything tappable is at least
  44 px high. Nothing may make the page scroll sideways. Respect the safe-area insets (`--safe-*`). Text stays
  at 14 px or more for anything a person must read. Test long labels and empty states (`sparse`, `bare`).
- **Accessible.** Real buttons and links, visible focus, `aria-live` only where a person must hear a change,
  works with the keyboard, readable by a screen reader. A hover-only feature is a bug: touch and keyboard
  must reach the same thing.

## How things move

One set of timings and curves, in `web/css/motion.css`: `--t-quick` (120 ms), `--t-base` (220 ms), `--t-slow`
(420 ms), `--t-breath` (900 ms), `--ease-out`, `--ease-in`, `--spring`, `--stagger`. Use them; do not invent
others.

1. A movement says what changed. Nothing moves for decoration.
2. A thing comes from where it belongs: a note grows out of its row, a sheet rises from the edge.
3. Arriving is slower than leaving (`--t-base` in, `--t-quick` out).
4. Only what is alive repeats: the lotus breathes, the live dot beats. Nothing else loops, except a short
   "working" pulse while a request is under way.
5. Move with `transform` and `opacity`. Never animate layout properties on a phone.
6. Information is never held back by an animation: the text is readable from the first frame.
7. `prefers-reduced-motion`: things appear and disappear without travelling. `app.css` ends with a blanket rule;
   JavaScript animations must check `reducedMotion()` from `dom.js` themselves.
8. Nothing re-animates on the 2-second tick. Lists are rebuilt only when their data changes (`changed()` in
   `dom.js`), and an arrival animates once, when the thing is new.

Where movement is spent: a note opening out of its row and
settling; the "Ask an agent" button turning into "calling", then into a link to the thread; a new issue
sliding into the list and a mended one leaving; a figure counting to its new value (`tween` in `tiles.js`);
the outlook's dashed line drawing itself forward from today; the days of the record appearing one after
another the first time they are seen; the page opening at once with the last reading and then coming alive.

## The note

One card for the whole page, in `web/js/note.js`, styled in `web/css/note.css`. Everything that wants a note opens
it through `bindNote(el, getModel)`. Nothing builds a popover of its own.

```js
bindNote(el, () => ({
  level: "warn",                // ok | watch | warn | crit | info: tints the note, picks the icon
  kicker: "Needs a look",       // small label above the title; left out, it follows from the level
  title: "Photo library is not running",
  detail: "It crashed or could not start",          // or null
  since: 1797222000.0,          // Unix seconds or null: shown as "Since yesterday 10:25 PM"
  next: "It stays down until someone starts it.",   // or null: shown under "What happens next"
  selfHeals: false,             // true | false | null: picks the small mark beside "What happens next"
  issueKey: "service.photo-library",   // or null. Set: the note may offer "Ask an agent"
  thread: null,                 // or { link, ts }: the note shows "Open the thread" in place of the button
  more: { href: "#/storage", label: "See the chart" },   // or null: one quiet link at the bottom
}));
```

Behaviour: with a mouse it opens after a short pause on hover and closes when the pointer leaves both the
element and the note; with a keyboard it opens on focus and closes on Escape or blur; on touch a tap opens it,
a tap elsewhere or a second tap closes it. It is placed beside or below its element, never off the screen,
with a small pointer towards the element. On a narrow screen it is as wide as the page allows (12 px margins).
While it is open it follows the readings (`getModel` is called again on every reading). Only one is open at a
time.
