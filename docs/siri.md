# Ask Siri how the server is

Nadi answers `GET /api/brief` with the whole reading in one or two plain sentences, written to be read aloud. An iPhone Shortcut can fetch that answer and speak it.

## Make the Shortcut

1. Open the **Shortcuts** app on the iPhone and tap **+** to start a new shortcut.

2. Add the action **Get Contents of URL**. In its URL field, type the address you open Nadi at, with `/api/brief` at the end:

   ```
   http://100.64.0.10:10800/api/brief
   ```

   If you set up the https address, use that one:

   ```
   https://homelab.example.ts.net:10443/api/brief
   ```

   Leave the method at GET.

3. Add the action **Speak Text**. It takes the result of the action above by itself.

4. Name the shortcut with the words you want to say, for example "How is my server".

Say "Hey Siri, how is my server". Siri runs the shortcut and speaks the answer, for example: "Needs a look. The CPU has been running hot, now at 92 degrees."

To read the answer on the screen instead, replace Speak Text with **Show Result**.

## It works only on the tailnet

The phone must be connected to Tailscale when you ask. Nadi listens only on the addresses in `[server] bind`, and the phone reaches those through the tailnet. With Tailscale off, the request fails and the shortcut stops with an error.

The brief needs no login, like the rest of the page. Any device that can open Nadi can ask for it.

## For other programs

The same address serves scripts and agents. Plain text is the default:

```sh
curl http://100.64.0.10:10800/api/brief
```

`?format=json` gives the same sentences with the level and the open issues:

```sh
curl 'http://100.64.0.10:10800/api/brief?format=json'
```

```json
{
  "level": "warn",
  "headline": "Needs a look",
  "text": "Needs a look. The CPU has been running hot, now at 92 degrees.",
  "issues": [{"key": "temp.cpu", "level": "warn", "title": "CPU is running hot"}],
  "ts": 1797222662.1
}
```

[API.md](../API.md) lists every field.
