"""The brief: the whole reading in one or two spoken sentences.

For a voice assistant ("how is my server?") and for other programs and agents that
want the answer without reading the whole snapshot. Built from the snapshot Nadi
already has, on request. No symbols a voice would stumble over: "52 degrees", not "52 °C".

    Homelab is at peace. Cool at 52 degrees, a third of memory in use, plugged in and fully charged.
    Homelab needs a look. Photo library is not running, and 2 more things need a look.

The words come from the verdict (rules.py), so the brief always agrees with the page.
What this module adds is the server's name, the headline turned into a state, and the
last step from text for the eye to text for the ear.
"""

import re

# The verdict's headline, said of the server: "At peace" -> "Homelab is at peace".
_STATE = {
    "ok": "is at peace",
    "watch": "is a little restless",
    "warn": "needs a look",
    "crit": "is in distress",
}

# How the verdict's summary counts the issues after the worst one. The brief says the
# same thing inside the sentence, so it stays at two sentences.
_MORE_RE = re.compile(r"\s*(?:One more thing needs a look|\d+ more things need a look)\.\s*$")

_UNITS = {"B": "byte", "KB": "kilobyte", "MB": "megabyte", "GB": "gigabyte", "TB": "terabyte"}


def as_json(snapshot):
    """{"level", "headline", "text", "issues": [{"key", "level", "title"}], "ts"}"""
    snapshot = snapshot or {}
    verdict = snapshot.get("verdict") or {}
    issues = [{"key": issue.get("key"), "level": issue.get("level"), "title": issue.get("title")}
              for issue in verdict.get("issues") or []]
    return {"level": verdict.get("level"), "headline": verdict.get("headline"),
            "text": text(snapshot), "issues": issues, "ts": snapshot.get("ts")}


def text(snapshot):
    """One or two plain sentences, ready to be read aloud."""
    snapshot = snapshot or {}
    name = " ".join(str((snapshot.get("host") or {}).get("name") or "").split()) or "The server"
    name = name[:1].upper() + name[1:]                  # a hostname is lower case; a sentence starts with a capital
    verdict = snapshot.get("verdict") or {}
    state = _STATE.get(verdict.get("level"))
    if state is None:
        return "%s has no reading yet." % name
    issues = verdict.get("issues") or []
    said = _MORE_RE.sub("", verdict.get("summary") or "").strip()
    if issues:
        said = said or "%s." % (issues[0].get("title") or "Something needs a look")     # the worst one comes first
        more = len(issues) - 1
        if more:
            tail = "one more thing needs a look" if more == 1 else "%d more things need a look" % more
            said = "%s, and %s." % (said.rstrip("."), tail)
    return ("%s %s. %s" % (name, state, spoken(said))).strip()


def _count(number, word):
    if number.endswith(".0"):
        number = number[:-2]                            # "3.0 GB" is said "3 gigabytes", not "3 point 0"
    return "%s %s" % (number, word if number == "1" else word + "s")


def spoken(text):
    """Text written for the eye, made fit for the ear: no sign a voice reads out wrong or skips.

    "92 °C" becomes "92 degrees", "91%" becomes "91 percent", "1.5 GB" becomes
    "1.5 gigabytes", and what stood in brackets is set off with commas.
    """
    text = re.sub(r"(\d+(?:\.\d+)?)\s*°\s*C\b", lambda m: _count(m.group(1), "degree"), text)
    text = re.sub(r"\s*°\s*C\b|\s*°", " degrees", text)
    text = re.sub(r"\s*%", " percent", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s?(TB|GB|MB|KB|B)\b", lambda m: _count(m.group(1), _UNITS[m.group(2)]), text)
    # "charging (85 percent)." -> "charging, 85 percent." and "a task (backup) stopped" -> "a task, backup, stopped"
    text = re.sub(r"\s*\(([^()]*)\)(?=\s*\w)", r", \1,", text)
    text = re.sub(r"\s*\(([^()]*)\)", r", \1", text)
    text = re.sub(r"\s*[()]\s*", " ", text)
    text = re.sub(r"\s*[\u2014\u2013]\s*", ", ", text)        # a dash between two thoughts is a pause
    text = text.replace("&", " and ")
    text = re.sub(r"\s+", " ", text)
    return re.sub(r"\s+([,.])", r"\1", text).strip()
