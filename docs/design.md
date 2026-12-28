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
- **The glow behind the lotus** (`.lotus-stage::before`, in `--mood`, as strong as `--glow`) fades to nothing before it
  meets anything that would cut it: the top bar above, the tabs and the room beside it on a desktop, the sides of the
  screen on a phone. The bars stay solid paper and the glow ends short of them. On a desktop its width follows
  `--gap`, the space between the two columns. If the lotus or a bar moves, check that it still ends in time.
- **Icons** are the hand-drawn line icons of `web/js/icons.js` (1.6 px stroke, round caps). A new icon is drawn
  in the same hand and added there. No emoji on the page, no icon fonts.
- **Words before numbers.** Every figure sits beside a plain sentence saying what it means. Reuse `format.js`
  (`when`, `duration`, `ago`, `bytes` and the rest) so dates and sizes read the same everywhere.
- **Levels** are always icon + word, never colour alone: `levelIcon(level)` and the words "Keep an eye",
  "Needs a look", "Act now" (`tiles.js`), and "Good news" for recoveries.
- **Small screen first.** Design at 360 to 430 px wide, then check 768, 1024 and 1440. Anything tappable is at least
  44 px high. Nothing may make the page scroll sideways. Respect the safe-area insets (`--safe-*`). Text stays
  at 14 px or more for anything a person must read. Labels are the exception: a kicker, a status word, an
  axis word or a tab's name may be smaller, and never under 11 px. Test long labels and empty states
  (`sparse`, `bare`).
- **Accessible.** Real buttons and links, visible focus, `aria-live` only where a person must hear a change,
  works with the keyboard, readable by a screen reader. A hover-only feature is a bug: touch and keyboard
  must reach the same thing.

## The layout

The page is written once, in `web/index.html`, and it is four rooms at every width: Pulse, Running, Journal and
Doors. The page never grows into one long scroll. `web/js/rooms.js` keeps them. Its `PLAN` says which section lives
in which room, for every width, and the tab of a room shows the level's icon when the room holds an issue
(`ROOM_OF_SECTION`, worked out from `PLAN`). The tabs are a real tablist: the arrow keys, Home and End move along them
and choose the room at once, and a screen reader hears the room's name and its mark ("Running, needs a look"), set whole as the tab's label. A tap
on the tab of the room that shows leads back to its top. The room never goes into the address, because the detail
sheet owns the hash. The chosen room is kept on the device (`nadi-room` in localStorage), one value for every width,
so a reload or a window that crosses 768 px opens the same room.

- **Phone, under 768 px.** The rooms stand side by side. A swipe sideways or a tab at the bottom of the screen moves
  between them, and each room scrolls on its own. Pulse holds the lotus, the verdict and the vitals. Running holds
  what is running, the containers, the demos and the busy programs. Journal holds the night shift and the journal.
  Doors holds the ways in, the shared folders, the server card, the machine and the foot. In the three other rooms
  the verdict's icon and word take the place of the name in the top bar, and a tap on them leads back to Pulse.
- **Tablet, 768 to 1023 px.** The lotus beside the verdict, with the machine under the lotus. Under them the strip of
  tabs, which sticks under the top bar once the page is scrolled to it, and under the strip the room. A room stands
  in two stacks: at 768 px each stack is 336 px wide, and every section reads well at that width.
- **Desktop, 1024 px and wider.** The lotus, the verdict with its issues and the machine stay in a column on the left
  while the right side scrolls. The strip of tabs stands at the top of the right side and sticks under the top bar.
  Pulse here holds the vitals and the uptime tile (the lotus is already on the left). From 1180 px, the width of a
  tablet held sideways, a room stands in two stacks. Between 1024 and 1179 px the lotus column leaves too little for
  that, and a room is one column.

The rooms from a tablet up:

| Room | Left stack | Right stack |
|---|---|---|
| Pulse | the vitals and the uptime tile | |
| Running | What is running, Containers | Left running, Busy right now |
| Journal | Night shift (with the updates) | Journal |
| Doors | Ways in, Shared folders | the server card |

The foot stands under the room from a tablet up, whichever room is chosen.

Rules for the rooms:

- **Two stacks.** Each stack is a `.sections-col`, a column of its own, so a short card never leaves a hole beside a
  tall one. Do not lay the sections out in rows. A stack with nothing showing in it takes no room, and the other
  stack has the room's whole width. Where a room is one column (a phone, a desktop under 1180 px) the stacks
  dissolve and the `order` values in `app.css` put the sections back in the order of the room.
- **A room with nothing in it** says so in one plain sentence (`.room-empty`), never a blank page.
- **A link to a row leads into its room.** A note's quiet link ("See the service"), or any link to a place in a
  room, chooses that room first and then brings the place into view, at every width (`revealInRoom`).
- **A room keeps its place.** On a phone each room scrolls on its own. From a tablet up, a room that was scrolled into
  opens again where it was left, and a new room opens at its top, right under the strip.
- **The journal fills its room.** It is the one list that can be longer or shorter, and Journal is its home. Where the
  room has two stacks the journal has one of its own, and it shows as many entries as the window can show without
  scrolling: down to the bottom of the window under the strip, above the time bar when that is out. When the night
  shift beside it reaches further down, the journal ends level with it instead. Never fewer than four
  (`fitJournal` in `sections.js`). On one column it shows seven and the room scrolls, because there the night shift
  stands above it and a full window would leave only three or four. "Show all" opens the rest at every width.
- **The shelf of lamps** is three a row on a phone and on a stack under 360 px, four where its stack is 360 px or
  more (a container query in `running.css`), and as many as fit at 82 px on a laptop under 1180 px, where the room is
  one column. A lamp's Open stands right under its name, a 44 px target that reaches over the lamp's empty bottom
  edge, so it makes the lamp one line taller, never a row. A container's Open stands at the end of its line of facts.
- **The ways in** are two by two in a stack, and one row of four where their stack is 600 px wide or more (a container
  query in `rooms.css`).
- **The machine** stands under the lotus from a tablet up. On a desktop it shows as many lines as the window has room
  for. On a tablet it shows the lines that fit beside the issues. On a phone it is a heading in the Doors room. A tap
  on the heading unfolds or folds it everywhere.
- **A section says its state before it lists anything.** What is running is a shelf of lamps, lit while a service
  runs. The night shift is one chart: a day back and a day ahead, with now in the middle. Its names take the width
  that the three words of the axis can spare, measured on the card itself. Uptime is a tile beside the six vitals.
  What lies behind each (a lamp, a job, the thirty days) opens in the note or in the sheet.
- **What docks and what sticks.** The top bar sticks at every width; the strip sticks under it from a tablet up.
  `main.js` measures them and sets `--top-h` (the top bar, taller while the connection banner or the Rewind ribbon
  shows) and `--dock-h` (Rewind's time bar where it is docked over the page). The page leaves both free: the strip
  sticks at `--top-h`, `html`'s scroll padding keeps a place it is sent to clear of the bars, and from a tablet up
  the page's bottom padding grows by `--dock-h`, so nothing is ever hidden behind the time bar. On a phone the time
  bar stands in the page between the room and the tabs, so the room only gets shorter. A note keeps clear of all of
  them.

Places kept for later parts, each a real element that waits `hidden` until its part fills it and shows it:

- `#sec-containers` in Running (its list is `#containers-list`, its count `#containers-count`, the sentence that says
  its state before the list `#containers-say`; `web/js/running.js` fills it), and
  `#sec-machine-card`, the server card, in Doors (its card is `#machine-card`). Each has an `order` value and a
  place in `PLAN`; an issue `container.<name>` marks the Running tab.
- The logs panel, `<dialog id="logs">`, in the frame of the detail sheet: a panel from the right on a laptop, a sheet
  the height of the screen on a phone. Its body is `#logs-body`, its close button `#logs-close`. Opening and closing
  it (the `is-open` class, as the detail sheet does) is the logs part's work.
- Rewind's button, `#rewind-btn`, in the top bar before the theme switch; its ribbon, `#rewind-ribbon` (fill
  `#rewind-ribbon-in`), under the top bar; its time bar, `#timebar` (fill `#timebar-in`), docked at the bottom.
  Showing either one changes `--top-h` or `--dock-h` by itself; nothing else needs to be told.

While the page shows a minute of the past (`rewind.js`), `html[data-rewound]` is set: `full`, or `vitals` where
that minute kept only the vitals. Nothing can be pressed in the past. Every button or link that does something
to the server, or opens the present (Open, Copy), carries `data-act` (`agent`, `service`, `demo`, `run`, `restart`,
`upgrade`, `open`, `copy`, …). `rewind.css` hides them all, a click on one is stopped, and `postAction` in
`actions.js` refuses while rewound. A new action needs `data-act` and goes through `postAction`. Two exceptions, both
reading (`READS` in `rewind.js`): `data-act="logs"`, "See the logs", stays and opens the lines up to the end of the
minute shown (Rewind calls `logsMoment` whenever the page turns), and `data-act="copy-logs"`, the logs panel's Copy,
stays and copies those lines. Held answers of a press of now (a service, a container, a job started
from here) are never laid over a moment, a note's `extra` part is left out, and a note says "At 3:12 AM". The server
card stays, says that it shows a minute of the past, and has no buttons. A restart from here under way takes the page
back to now, so its words are never hidden. A part a moment did not keep says "Not kept", never what it would say about now ("No battery", "a
network cable"), and never "··" (the Uptime tile). What belongs to now goes while the page shows the past: the
greeting is hidden (its place stays), "What is running" says "What was running", the pill in the top bar says
"past" with a hollow dot that does not beat, the verdict is not read out (`aria-live="off"`, so scrubbing is not
read minute by minute), and on a phone the verdict in the top bar has the Rewind clock before its icon. From a
tablet up the strip of tabs takes the same wash as the paper. Moving through time animates nothing under the top
bar (`rewind.css`).

Rewind says a time one way everywhere: `atWords` ("3:12 AM yesterday", "3:12 AM on Monday"), in the time bar,
the ribbon, a note ("At 3:12 AM yesterday"), the sheet and the bar's sentences. There is one "Back to now", in the
time bar; the chip that says how now is also leads back. On a phone the time bar says the time, so the ribbon is
only that chip and stands only when there is one. The time bar's parts are in the order a laptop shows them (the
time, −15, −1, the strip, +1, +15, the range, Back to now), so Tab follows the eye. A gap on the strip is never
thinner than 3 px. A way into the past from a note ("See this moment", "See when it started") gives the strip the
focus, and "See when it started" goes to the first minute kept after the issue began, where the page already shows
it. The store keeps live readings coming in underneath (`liveState()`, the `behind` event). They are
drawn again only on the way back to now.

A new section needs a place in one of the two stacks of its room in `index.html`, an `order` value in `app.css` and a
line in `PLAN` in `rooms.js`. If it can hold an issue, `sectionOfIssue` in `vitals.js` needs to name it, so the right
tab shows the mark.

In a room on an iPhone, anything drawn on top of a part that never stops moving needs a layer of its own.
Without one, Safari paints it underneath and it is gone. The number in the centre of the lotus has such a
layer (`.orb-face` in `app.css`). A desktop browser does not show this fault, so check it on an iPhone or in
the iOS Simulator.

The rooms were chosen for the phone on 17 December 2026, and for every width in Nadi 1.5. Two other layouts were
built and turned down, and should not be proposed again. One kept the lotus pinned behind a sheet that was pulled up
over it. The other was a digest of one line for each part, and a tap opened the part in a sheet.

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
another the first time they are seen; the mark behind a tab moving with the finger from one room to the next on
a phone, and gliding to the chosen tab on a wider screen; the page opening at once with the last reading and then
coming alive.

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
  service: { key: "photo-library", name: "Photo library", can: ["start"] },   // or left out: the buttons of a service
  logs: { kind: "job", key: "backup" },   // or left out: "See the logs" (a service's comes from `service` by itself)
}));
```

Behaviour: with a mouse it opens after a short pause on hover and closes when the pointer leaves both the
element and the note; with a keyboard it opens on focus and closes on Escape or blur; on touch a tap opens it,
a tap elsewhere or a second tap closes it. It is placed beside or below its element, never off the screen,
with a small pointer towards the element. On a narrow screen it is as wide as the page allows (12 px margins).
A service has buttons only when its settings name some, and the note shows only those that fit its state. Start is
one press. Stop and Restart open a question in the same place, with the way out on the left. While a press is under
way one line with the working pulse stands where the buttons were. What came of it is the note itself: its words, its
tint and the lamp behind it change. Only a try that failed adds a sentence.

A model may also carry `extra: { sig, build(api), closed() }`, a part of the note that `web/js/running.js` builds: the
Open link with the host of its address, "Watch it" on a service Nadi found by itself (or the lines to paste, with
Copy), and a container's Restart with its question. It is built again only when `sig` changes. Everything a person can press
carries `data-act`, so Rewind can put it away while the page shows the past.

"Watch it" is one press, because one press takes it back. The service then goes by another key, so its row is a new
one: the open note moves over to it (`renameNote`), says "Nadi watches it now" and has "Undo" beside that. Once the note
was closed, the way back is the quiet "Stop watching it". A try that failed keeps the button, says why, and
shows the lines to paste under it. An open note may change sides only when it has grown further up than the page scrolls.

The note's buttons stand by weight. The one thing to do (Start, Run now, Watch it, a container's Restart) has a row of its
own; the quiet things, Open and "See the logs", share one row under it (a part marked `data-place="quiet"` goes
there), with the host Open leads to and its plain words under them; "Ask an agent" comes last. While a Stop or
Restart question is open, "Ask an agent" steps aside, so only one dark button shows. A note says each time once. A
service Nadi found by itself and that failed is out like a stopped lamp, with the neutral stop mark: it raises no
alarm, so it has no level's mark either.

While it is open it follows the readings (`getModel` is called again on every reading). Only one is open at a
time. A closed note is `inert`, and a Tab that leaves for anywhere outside the note closes it at once, so Tab past the
end of the page never lands in it.

A job's note also carries `job` (the job as its row has it) with `jobsOn` and `logsOn`, and `web/js/runnow.js` fills
its part: "Run now" (one press), the working pulse while it starts, "Running since …" with no button while it runs,
who started the last run once it ended, and a sentence when the server refused. Its "See the logs" is the note's own
(from `logs` in the model), so there is only ever one. The row under the
chart says the same in one line ("Running. Started by Asha at 6:03 PM.") and the run stands as a dot at now. That
line stands over the chart, so it has a layer of its own and the card's paper behind it: the line of now never
crosses it.

## The server card

`web/js/machine.js` fills `#sec-machine-card` in the Doors room where `actions.machine` is on. Its state comes first
(up since when, updates waiting, a restart waiting), then "Install updates" and "Restart the server", each with what
it last did or why it is not offered, as a sentence that says what to do. Restart asks first, in the card itself,
with the way out on the left. A visitor who may not press (`can_act` false) is told the facts, not when a button
comes back or to try again later. While the server restarts the top bar says so (not "lost touch"; on a phone its
verdict says "Restarting", never the last level), the page asks again
every few seconds, and once the stream is back it says how long the server was away. After 5 minutes it says plainly
that the server has not come back, and what to look at. Every button that acts, here and in the notes, carries
`data-act`, so Rewind can hide them while the page shows the past.

**The next quiet time** (`machine.restart_window`) stands first in "Restart the server", where the button is offered
to this visitor. `web/js/quiet.js` turns the window into words, `machine.js` draws them. The pattern, for any advice
about a good moment:

- One strong line that answers "now or later", then quieter lines for what comes after or before it. "Good time to
  restart: now until 2:30 PM." and "Then: Nightly backup at 2:40 PM." Or "Next quiet time: 2:10 to 4:00 PM." and
  "Before that: a Hermes job is running."
- The tick and the word "Good" only when the server itself said `now` in the last 6 minutes, everything was read and
  nothing was running. When a source could not be read, the end of a running job was a guess, or the start of a
  `later` window has passed and the server has not looked again, the line says "Looks quiet", has the plain clock, and
  a line under it says why.
- The page reads the window against the server's clock each time it draws (the last reading's `ts` and the time since),
  so "now" turns into "The quiet time is over" while the page stays open. The clock can end a good time. It can never
  begin one. Worked out more than 15 minutes ago, or in the future, it says that Nadi could not read what is planned.
- The time since the last reading comes from two clocks (`sinceHeard` in `store.js`): the device's own, which can be
  set back, and `performance.now()`, which may stand still while the device sleeps. The longer time counts. When they
  do not agree, the line only says "Looks quiet".
- While the server does not answer, the line says "Last heard: quiet until 2:30 PM." and never "now".
- It only advises: the button never changes. The question "Restart the server?" says in one sentence what a restart
  would interrupt, or what Nadi does not know. Only a "Good time" leaves that sentence out. It is set in place, so the
  buttons are not rebuilt under a finger.
- It changes quietly. It is not a live region, and it does not settle in again when its words change.
- A stretch of time is written by `span` and `until` in `format.js`: "2:10 to 4:00 PM", "tomorrow 11:30 PM to
  1:00 AM". The day is named when it is not today, and for the end when it is 12 hours away or more and on another day.

**What was checked** is the small disclosure for what stands behind a claim: closed, under the button, the same
`.share-help` as "First time on this Mac" in the shared folders. It lists each place with its count, says what could
not be read and what is not counted, and stays open when the part is drawn again.

## The logs panel

`web/js/logs.js` fills `<dialog id="logs">` (styles in `web/css/logs.css`). Everything opens it through
`openLogs({ kind, key, until })`; `logsButton(target)` makes a "See the logs" button and `mayReadLogs(target, st)`
says whether to offer one (only to who may read logs, and only for an entry whose `logs` is `true`). A note shows
"See the logs" by itself for a service, and for anything whose model has `logs`.

- The newest line is at the bottom, with its time, and a new day gets a heading. Under 480 px the time stands on its
  own line above the words, so the words have the whole width. A line at error level or worse is
  marked with the level's icon and "Needs a look", never colour alone. At most 200 lines stay while it follows.
- Under the title, a status line says what the panel is doing: following (the one living dot), paused while the tab
  is hidden or the device is offline, trying again, not following, or "Up to <time>" for Rewind's `until`. It is the
  panel's only polite live region, and it changes only when following starts, stops or fails. The lines are never
  read out one by one.
- Every answer that is not lines gets one plain sentence in the panel, the server's own `say` where it sent one.
- Log lines are text someone else wrote: text nodes only, never HTML, never a link. They are never kept anywhere, and
  closing the panel forgets them. Copy copies what is shown.
- Opening and closing follow the detail sheet: the title takes the focus, Escape, the close button, the backdrop or a
  drag down on a phone close it, and the focus goes back to what opened it (the same row, if its list was rebuilt).
