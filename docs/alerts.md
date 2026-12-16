# Alerts

Nadi can send a short message to your phone when the verdict gets worse, and one when it is fine again. Two services can carry the message: Telegram and ntfy. You can use one or both.

Alerts are off until the settings file has at least one `[[alerts.to]]` block. Every key is listed in [settings.md](settings.md#alerts).

The steps below use a terminal on the server. An ssh app on a phone is enough.

## Telegram

1. **Make a bot.** In Telegram, open a chat with `@BotFather` and send `/newbot`. Give the bot a name, then a username that ends in `bot`. BotFather answers with a token, a long line of digits and letters with a colon in it. Whoever has the token can send messages as your bot, so treat it like a password.

2. **Put the token in a file on the server.** The token never goes in the settings file.

   ```sh
   mkdir -p ~/.config/nadi
   chmod 700 ~/.config/nadi
   (umask 077 && cat > ~/.config/nadi/telegram.token)
   ```

   After the last command, paste the token, press Enter, then press Ctrl-D. `umask 077` makes the new file readable by your user only. Typing the token after `cat` keeps it out of the shell's history.

3. **Name the files in your settings.** In `nadi.toml` on your own computer:

   ```toml
   [alerts]
   link = "https://homelab.example.ts.net:10443"

   [[alerts.to]]
   kind = "telegram"
   token_file = "~/.config/nadi/telegram.token"
   chat_file = "~/.config/nadi/telegram.chat"
   ```

   `link` is the address the message opens. Use the address your phone opens Nadi at. Leave the line out and the message has no link.

4. **Deploy.** Run `./deploy.sh` on your own computer. It tells you whether the token file is on the server and closed to other accounts. It also says that the chat file is missing. That is expected at this point.

5. **Write to your bot once.** In Telegram, open the bot through the link BotFather gave you and press Start, or send it any message. A bot cannot write to you before you have written to it.

6. **Find your chat.** On the server:

   ```sh
   cd ~/nadi/backend
   NADI_CONFIG=~/nadi/nadi.toml python3 -m nadi.alerts chat
   ```

   It prints the chats that have written to your bot, and it can save the chat's id to the `chat_file` you named. To do that by hand instead, put the number it prints in the file yourself:

   ```sh
   (umask 077 && echo 123456789 > ~/.config/nadi/telegram.chat)
   ```

   Nadi reads the chat file again before each message, so nothing needs a restart.

7. **Send a test.** On the server, in the same folder:

   ```sh
   NADI_CONFIG=~/nadi/nadi.toml python3 -m nadi.alerts test
   ```

   Your phone gets one test message from every target in the settings file.

## ntfy

1. **Choose a topic.** Install the ntfy app on your phone and subscribe to a topic with a long name that nobody would guess, such as `a-long-name-nobody-guesses`. On the public server `ntfy.sh`, the name is the only lock. Anyone who knows it can read the topic and write to it.

2. **Name the topic in your settings.** In `nadi.toml` on your own computer:

   ```toml
   [[alerts.to]]
   kind = "ntfy"
   url = "https://ntfy.sh/a-long-name-nobody-guesses"
   ```

   If your ntfy server asks for an access token, put the token in a file on the server the same way as the Telegram token in step 2 above, and add `token_file = "~/.config/nadi/ntfy.token"` to the block.

3. **Deploy**, then send a test from the server:

   ```sh
   cd ~/nadi/backend
   NADI_CONFIG=~/nadi/nadi.toml python3 -m nadi.alerts test
   ```

## When a message is sent

- When the journal gains an entry at `min_level` or above. `min_level` is `"warn"` unless you change it. `"watch"` sends more messages, `"crit"` fewer.
- When something that was reported is fine again. `recoveries = false` switches that off.
- When the server has started again after a restart. `restarts = false` switches that off.

Several changes within 20 seconds go out as one message. A message that cannot be sent is tried three times and then dropped. The journal on the page still has the entry.

Nadi sends nothing while the server is well, and it runs no timer for alerts. It sends only when the journal gains an entry.

## What leaves the server

One message holds three things:

- the server's name, as the page shows it
- the title and the detail of the journal entry, for example "Photo library is not running"
- the address in `link`, if you set one

With Telegram the message passes through Telegram's servers. With ntfy it passes through the ntfy server in `url`. The request also carries the token, which is how the service knows the message is yours. No other reading leaves the server.

## What alerts cannot do

- **They cannot tell you that the whole server is off.** The server sends its own alerts. With no power or no network it sends nothing. With `restarts` on, you get a message once it is running again.
- **They cannot report that the internet is down while it is down.** The message has no way out. It is tried three times and then dropped.
- **A target that cannot be read is skipped.** If the token file or the chat is missing, Nadi writes one line in its log and still sends to the other targets. `./deploy.sh logs` shows the log.
