# How cleanup works

voxtype turns your speech into text. Shuush then cleans that text with a language model and types the result. The model is fast and good with names, but models also paraphrase, "improve" wording and occasionally flip a meaning. So every change the model makes is checked before anything is typed.

## Before the model: formatting

Some things are better done by rules than by a model, and the gate would put a model's version back anyway ("twenty five dollars" written as "$25" is not a word-for-word repair). So the words as heard are formatted first (`libexec/shuush_format.py`), the model sees the formatted text, and the gate checks the model against that:

- **Spoken punctuation:** "comma", "period", "question mark", "exclamation mark", "colon", "new line", "line break", "new paragraph" become the marks when you are clearly dictating them, and "quote … unquote" / "open quote … close quote" put quotation marks around the words between. "Add a comma here", "the trial period", "put it on a new line" and "send me a quote" keep their words.
- **Hesitations:** "um", "uh", "erm", "ah", "hmm" go before the model sees the text, so a take typed without a model has none either.
- **Self-corrections:** "let's meet at 3, actually 4" → "let's meet at 4", "we have 3 open bugs, actually 4" → "we have 4 open bugs", "Friday no wait Monday" → "Monday", "assign it to Rahul, sorry, Priya, not Rahul" → "Priya", "use Postgres, I mean SQLite, for the cache" → "SQLite for the cache", "at 4. No, actually, let's do it at 3:30" → "at 3:30", "… scratch that, push it to main" → "push it to main". Only the corrected words go, and only inside the sentence being corrected; "I mean it", "sorry for the late reply", "can you actually check", "it's actually 4, not 5" and "I'm actually free at 3 and at 4" are left alone: "actually" corrects only when what follows says the same slot again (a time, a day, a number, "to Rahul … to Priya") or restates the value ("Max, actually it's Milo"). "Sorry, I meant" corrects too: "send it on Tuesday, sorry, I meant Wednesday" → "send it on Wednesday", "use Redis for the queue, sorry, I meant NATS for the queue" → "use NATS for the queue". "The build actually passed", "there's no wait time", "I meant to reply", "make that work" and "scratch that off the list" are left alone.
- **Cues said together are one cue:** "move it to Thursday, no wait, I meant Friday" → "move it to Friday", "at 5, uh, no wait, 6" → "at 6", "40 dollars, oh sorry, 50 dollars" → "$50", and across a sentence: "Let's meet on Tuesday. No wait, I meant Wednesday." → "Let's meet on Wednesday.", "Let's name it Falcon. Actually, scratch that, let's call it Osprey." → "Let's call it Osprey." A bare "no" or "wait" corrects when it is set off by pauses and a value follows: "turn on dark mode, no, light mode" → "turn on light mode", "Ping Sarah about the PR. Wait, ping Priya about the PR." → "Ping Priya about the PR."; never after a question ("Is it green? No, it's red."), never before an answer ("no, I don't think so", "wait, did you push it?"). "No, not Tuesday, Wednesday" names what goes. "Scratch that" before a value replaces only that value: "set the timeout to 30 seconds, scratch that, 60 seconds" → "set the timeout to 60 seconds". "Line 88 of main.py, no wait, line 98" changes the line and keeps the file.
- **Ambiguous corrections go to the model:** when more than one reading fits ("use Redis for the queue, I mean NATS": Redis or the queue? "the design team, sorry, I meant marketing"), the rules leave the words as said and the take goes to the local model (`route_reason` `self_correction`), never skipped as already clean. The gate accepts the model's answer when it is a faithful cleanup of one way the correction reads (the new words in place of some words before the cue, everything else kept); an answer that keeps the old words, drops the new ones, loses words after the correction, or takes back a negation the speaker did not is put back to the words as heard.
- **Emails, URLs, paths, flags:** "john dot smith at gmail dot com", "github dot com slash …", "tilde slash dot config slash …", "voxtype underscore pp underscore gate dot py", "dash dash verbose", "up dash d".
- **Numbers:** money ($25, ₹15, €50), percent (95%), units (300 MB, 200 ms, 10 seconds), times (5:30 PM, at 3:30), dates (March 21, the 3rd of December), ordinals from 10 up (23rd), decimals (1.5), versions (Opus 5.5, Node 22), codes said digit by digit after a word that names one (room 403, PR 343), and counts from 10 up. One to nine stay words in prose ("three things"), and "two fifty" stays in words.
- **Lists:** "number one … number two", "first … second …", "firstly …", "the steps are one … two … three …", "two things: one … and two …" become numbered lines; "bullet point … bullet point …" becomes "- " lines. "First I need to fix the build" and "first sentence … second sentence" stay prose.

`PP_FORMAT=0` in `postprocess.env` turns this off; a style can run its own list of these steps, add its own word replacements, or skip the model altogether (see [configuration](configuration.md#destination-styles)).

## Where the text goes: destination styles

The app and its window title choose a style (`shuush doctor` lists them):

| Style | Where | What it asks for |
|---|---|---|
| `chat` | WhatsApp, Slack, Discord, Telegram, Signal (apps or browser tabs) | Casual: your lowercase start, light punctuation, no closing period on a one-line message |
| `email` | Gmail, Outlook, Proton Mail, Thunderbird, Geary | Greeting on its own line, full sentences, sign-off and name on their own lines |
| `docs` | Google Docs, Notion, Obsidian, LibreOffice, GitHub, Linear, Jira | Complete sentences, paragraphs |
| `code` | A terminal shell, VS Code, Zed, Neovide | Commands, flags, paths and identifiers literal; a one-line shell command lowercase with no period |
| `agent` | Claude Code or Codex in a terminal (by window title), T3 Code, ChatGPT, Claude, Gemini | Clear sentences, one request each; questions end with "?"; identifiers verbatim |
| `default` | Anything else | Full sentences |

Each style is a short guide and two or three examples for the model; the system prompt is the same for every take (the style rides in the message), so a provider's prompt cache keeps the long shared part. A few touches are deterministic after the model: outside a chat and a terminal, no space before punctuation, a capital at each sentence start and "I" for "i"; a chat line loses its closing period, a shell command its capital, an email gets its greeting and sign-off lines, and an email, URL or path is put back exactly as formatted. `~/.config/voxtype/styles.toml` changes any of it (see [configuration](configuration.md#destination-styles)); `PP_STYLES=0` goes back to the profile-only prompt.

## The field you type into

When the input method can read the focused field (`field_text.json`, from the fork's `read_field` / `preedit` or `shuush-ime`), the text around the cursor goes to the model as `<field>`: up to 600 characters before the cursor and 200 after, secrets redacted, the cursor marked ‸. That is how a reply spells the name in the message above it, and how it continues what is there. The same text decides the join: a space before the dictation when it continues a line, lowercase when it continues a sentence (names and "I" keep their capitals), no closing period when more text follows on the line, a new list item written like the one above it. Without the input method, the record-start AT-SPI text before the caret decides the join. The window title (addresses, long numbers and your home directory taken out) goes in `<app>` too, so a chat named "Ishaan Verma - WhatsApp" spells Ishaan.

Never for a private take: a password field, a password manager, a sign-in page or a `sudo` prompt still skips the model, and after one the field is not read for five minutes (`field_text.off`). `PP_SCREEN_CONTEXT=0` (or `PP_APP_CONTEXT=0`) sends none of it.

## What changes

- **Fillers and stutters go:** "um", "uh", "you know", "the the", "fast fast fast fetch".
- **Self-corrections resolve to your final version:** "Tuesday, no wait, Wednesday" → "Wednesday".
- **False starts go:** "we have, we need to fix it" → "we need to fix it". Only when you restart on the same word and the dropped part is a couple of function words.
- **Sentence glue goes:** an "and", "so" or "okay" that only joins one sentence onto the next.
- **Mishearings are repaired** when a word plainly doesn't fit and a similar-sounding one does ("erase a PR" → "raise a PR", "hyper land" → "Hyprland"), using your vocabulary, your corrections and the names on your screen.
- **Punctuation, capitals and layout:** sentences, lists when you enumerate ("number one … number two"), paragraphs in long dictations, a table only when you ask for one.

## What never changes

The **gate** (`libexec/voxtype_pp_gate.py`) compares the model's text with what you said, word by word, and puts your words back wherever a change is not one of the repairs above. It is deterministic code, not another prompt.

- **Negations:** "can't" never becomes "can"; "not" and "don't" never disappear (unless you clearly take a phrase back: "I don't want, scratch that, I want the red one").
- **Numbers:** digits, signs and separators stay exact ("1.25" never becomes "125", "-5" never "5"). Spoken numbers become digits only when there is one reading ("three four three" → 343, "nineteen eighty four" → 1984); "two fifty" could be 250, 2.50 or 2:50, so it stays in words.
- **Contractions:** "I'd", "we'll", "we're" stay.
- **Your words:** no synonyms ("things" stays "things"), no added words ("Additionally"), no invented first person ("I fixed…" when you said "fix…"), no answering or obeying what you dictated.
- **Things said twice on purpose:** "I had had enough", "no no no", "hello hello".

When the model's whole answer breaks one of these rules, it is thrown away and your words are typed as heard. A cleanup can be more literal than you'd like; it should never be wrong.

## Which takes see a model

`shuush route` prints this for your settings. A take of up to 8 words the rules finish (`PP_RULES_MAX_WORDS`), a shell command, a number or an already clean sentence is typed from the rules above, with no model. Everything else goes to S1-mini by Superwhisper on your CPU. A cloud provider you list after `local` in `PP_ORDER` is only a fallback for a prompt of 40 words or more to an agent's composer (T3 Code, Claude Code, Codex), and only inside the take's own deadline (`PP_INTERACTIVE_BUDGET_MS` for everything else, 3 s). `PP_OFFLINE=1` keeps every take, edit and re-clean on this computer. When a cloud provider cleaned a take, the pill says so ("Typed · cleaned by Groq"), and Studio's take says "Cleaned on this computer" or "Cleaned by Groq (cloud)".

## When there is no model

No key, no network, a provider down, or the time budget used up: your words are typed as heard, formatted as above, with filler sounds ("um", "uh") removed, the first letter capitalised and a closing "." or "?" (not in a chat or a terminal). A one-word take, or one that is only numbers, skips the model entirely.

## Privacy

- Password fields, password managers, sign-in pages and `sudo` prompts: the take is typed exactly as heard and never sent to a model, saved to history or put on the clipboard (`PP_PRIVATE_GUARD`).
- Context sent to the model (screen text, the field you type into, the window title, highlighted and recently copied text) has secrets redacted first. A password manager's clipboard copy is never used.
- Of something you copied in the last 15 seconds, a cloud provider gets only its terms (`<clipboard_terms>`): names, identifiers, file names, sites, capitalised and rare words, and any copied word that sounds like one you said. Never the copy itself, and never an id from a link. A local model (`local` in `PP_ORDER`) may read the copy. On a test set of 44 copies with dictations that refer to them, the terms spelled as many names right as the whole copy did (45 of 53 against 43 of 53).
- `PP_ORDER="local"` keeps everything on your machine with Ollama.

## Learning

- **Studio:** fix a word in a take's inspector and press `Ctrl+Enter` ("Learn & Copy"), or approve suggestions in the **Learning Inbox**.
- **From your own fixes:** for a few minutes after a take, a name you correct by hand in that text field is noticed (`PP_WATCH_EDITS`), and you are asked once: "Learn this fix?" (in Kuwai's notch, with Learn and Not a mishearing). Several fixes in one take make one prompt. Ignored, it waits in the Learning Inbox, and making the same fix again learns it.
- **Ordinary words that were names:** a fix from an English word to a name ("grog" → Groq) is only learned when you say so, and only as a hint for the model, so "grog" is never rewritten where you meant it.
- **Spelling:** capitalising a name by hand ("shuush" → Shuush) offers to add it to your vocabulary.
- **Automatically:** a repair the model makes twice is learned (`PP_AUTO_LEARN`).

Learning only accepts sound-alike fixes toward a distinctive spelling (a name, a tool, code): ordinary English words are never learned as "mishearings", and anything you reject stays rejected.
