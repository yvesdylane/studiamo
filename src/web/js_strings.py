"""Text the browser scripts show (static/js/*.js and the inline scripts),
listed here so pybabel extracts it. base.html hands the translations to the
page as window.I18N, and the scripts look them up with tr("…").
"""

from __future__ import annotations

from flask_babel import gettext


def N_(text: str) -> str:
    """Marks text for extraction; translated later, in table()."""
    return text

JS_STRINGS = [
    # exam-guard.js
    N_("LEAVE THE EXAM?"),
    N_("LEAVE FULL SCREEN?"),
    N_("Leaving full screen submits your exam now, with the answers you have given so far. You cannot come back to it."),
    N_("YES, SUBMIT MY EXAM"),
    N_("NO, CONTINUE THE EXAM"),
    N_("Going back or leaving this page submits your exam now, with the answers you have given so far. You cannot come back to it."),
    N_("SUBMIT AND LEAVE"),
    N_("STAY IN THE EXAM"),
    N_("Your browser did not allow full screen. Press the button again, or allow full screen for this site."),
    N_("YOU LEFT THE EXAM"),
    N_("Leaving the exam (another tab, another app, or minimising) is recorded and your lecturer sees it."),
    N_("If you leave once more, your exam is submitted automatically."),
    N_("After %(n)s more times, your exam is submitted automatically."),
    N_("BACK TO THE EXAM"),
    N_("This device cannot show the exam in full screen, so the exam cannot be taken on it. Continue on a computer, or on an Android phone or tablet in Chrome: your timer keeps running."),
    N_("MAKE THE EXAM FULL SIZE"),
    N_("The exam window is smaller than the screen (split screen, or a pop-up or floating window). The questions stay hidden until the exam fills the whole screen again."),
    N_("IT FILLS THE SCREEN NOW"),
    # note-editor.js
    N_("Edit"),
    N_("Move up"),
    N_("Move down"),
    N_("Delete block"),
    N_("Source of this block"),
    N_("APPLY"),
    N_("CANCEL"),
    N_("Link address (https://…)"),
    N_("Upload failed"),
    N_("Choose a file or paste some text."),
    N_("Converting with your AI… this can take a minute or two."),
    N_("Importing…"),
    N_("Import failed"),
    N_("Converted by %(model)s."),
    N_("Imported without AI."),
    N_("Check the %(n)s problem(s) shown above the preview."),
    N_("Ctrl+Z undoes it. Save when it looks right."),
    # smd.js
    N_("Stopped: the program ran for more than %(n)s s."),
    N_("Loading Python (the first run takes a few seconds)…"),
    N_("Python did not load. Check your connection and try again."),
    N_("Running…"),
    # tests/take.html
    N_("%(n)s question(s) have no answer. Submit anyway?"),
    N_("Question %(n)s of %(total)s"),
    N_("Checked at %(time)s."),
    N_("Question %(n)s, answered"),
    N_("Question %(n)s, not answered"),
    # assistant.js
    N_("You"),
    N_("Assistant"),
    N_("Thinking… (it can take a minute)"),
    N_("Something went wrong. Try again."),
    N_("Could not reach the server. Check your connection."),
    # entry-check.js
    N_("This browser cannot use a camera here. Use a recent Chrome, Firefox, Edge or Safari, on a secure (https) address."),
    N_("working"),
    N_("no picture"),
    N_("not working"),
    N_("say something…"),
    N_("TURN IT ON AGAIN"),
    N_("The camera or microphone was not allowed. Allow them for this site (the icon next to the address), then press the button again."),
    N_("No camera or microphone was found, or another app is using it."),
    N_("This browser cannot record video. Use a recent Chrome, Firefox, Edge or Safari."),
    N_("Sending… %(n)s%"),
    N_("Sending failed. Try again."),
    N_("Sending failed. Check your connection and try again."),
    # join/join.html
    N_("Character %(n)s of 6"),
]


def table() -> dict[str, str]:
    """{english: translation} for the current language (empty in English)."""
    return {s: t for s in JS_STRINGS if (t := gettext(s)) != s}
