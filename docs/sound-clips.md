# Sound clips in dictation

Say a sound while you dictate, "the monster should growl, like *grrrr*", "whenever you block, *bonk*", and Shuush cuts each sound from the take's own audio into a WAV clip, puts a placeholder where you made it, and sends the clip along with the text:

> Whenever you block, [bonk] whenever you hit, [kablow] whenever you kick, [shpank]

with `bonk.wav`, `kablow.wav` and `shpank.wav` attached in an agent's composer, their paths after the placeholders in a terminal, or a receipt naming the folder anywhere else. An agent can then use the clips (as sound effects, as a reference for a voice, …).

Off by default. Turn it on with `PP_SOUND_CLIPS=1` in `~/.config/voxtype/postprocess.env`, or **Settings → Cleanup → Sound clips** in Studio. It needs the take's own audio, which the [companion fork](voxtype-fork.md) keeps (`recent_takes/<take>.wav`, only for a field it could vouch for); on stock voxtype nothing is cut and the text is unchanged.

## How a sound is found

After the take, `libexec/shuush_sound_clips.py detect` (in the background, while the cleanup runs) compares the words' times with an energy track of the take's audio (10 ms frames: level, periodicity, spectral flatness):

- **A sound with no word.** A stretch where your voice was loud and voiced but no word was heard: at least 200 ms, stretches closer than 150 ms joined, 60 ms padding at each edge.
- **A word that is a sound.** The recogniser often spells the sound: a consonant held three times or more (`grrrr`, `brrr`, `shhh`), no vowel at all (`grr`, `psst`, `pfft`, `tsk`), a vowel held four times (`krouuuu`, not `sooo` or `noooo`), a word that is only ever a sound (`bonk`, `kablow`, `pew`, `whoosh`), or an ordinary word said as one (`Bang!`, `block, boom, whenever`, `like, growl`). `hmm`, `um`, `uh`, `ahh` and `errr` are hesitations, never sounds.

Turned away: pauses (no sound), breaths (quiet against your own speech, unvoiced), coughs (short and half noise), lip smacks (too short) and room noise (at the floor). A long unvoiced hiss said on purpose ("pshhh") counts only when it is held for at least 350 ms close to speaking level.

At most `PP_SOUND_CLIPS_MAX` (6) sounds a take, each at most `PP_SOUND_CLIPS_MAX_MS` (3000 ms).

### Word times

The words' times come from, in order:

1. the take's `words.json` (`voxtype transcribe --json --words` format);
2. the fork's warm model over `$XDG_RUNTIME_DIR/voxtype/transcribe.sock` (commit aa7a7566). The daemon answers only while it is idle, which is the case with [`PP_DELIVERY=shuush`](configuration.md#shuush-delivery-pp_deliveryshuush-opt-in) (the daemon goes idle right after recognition). Shuush speaks the socket itself and never falls back to `voxtype transcribe`, which would load a second copy of the model while you wait;
3. an estimate: the heard words laid over the take's voiced islands by their expected length. A sound held apart from the words by a short pause is found; one run straight into a word is not.

### How well it works

`tests/eval/sound_clips_eval.py` (offline: espeak-ng speech a word at a time, synthetic growls, lip trills, gliding "krouuu", "bonk", "pew" and held "pshhh", and sound words the recogniser would spell; against breaths, single and double coughs, lip smacks, pauses, "um" and "hmm", keyboard clicks over fan noise and mains hum; sounds 0–350 ms after the words, −12 to +3 dB around their usual level), 200 takes, seed 7:

| Word times | Precision | Recall | Placeholder after the right word | False clips per take without sounds |
|---|---|---|---|---|
| From the recogniser (`words.json`, the warm model) | 1.000 | 0.949 | 1.000 | 0.00 |
| Estimated (no word times) | 0.838 | 0.466 | 0.789 | 0.01 |

Recall by kind with word times: bonk 34/34, glide 32/32, growl 28/29, pew 32/32, pshh 28/39, trill 32/32, spelled sound words 36/36; the misses are mostly quiet "pshhh"s (unvoiced and below speaking level). Without word times a gap must also sound steady (not like syllables) before it counts, which keeps false clips rare at the cost of half the sounds; a growl's rough voicing reads like syllables there (2/29). Synthetic speech is cleaner than a real voice: expect lower numbers on real takes, mostly from the estimate. With `PP_DELIVERY=daemon` (the default) the daemon is busy while the cleanup runs, so the estimate is what you get: use `PP_DELIVERY=shuush` for sound clips.

## The clips

Each sound is cut from the take's audio at its own sample rate, as 16-bit mono WAV, peak-normalised to −1 dBFS with 10 ms fades. A clip is named after the recogniser's spelling (`bonk.wav`, letters, digits and `-` only), else `sound-1.wav`, `sound-2.wav`; a name used twice gets `-2`.

They are kept in `$XDG_DATA_HOME/shuush/clips/<take>/` (`~/.local/share/shuush/clips/`; folders `0700`, files `0600`) for `PP_SOUND_CLIPS_DAYS` days (7), and the oldest takes go first once all of them pass `PP_SOUND_CLIPS_MAX_MB` (200).

```sh
shuush clips              # takes with clips, newest first
shuush clips open [TAKE]  # the folder in your file manager
shuush clips clear [TAKE] # delete them all, or one take's
shuush clips prune        # apply the limits now
shuush clips path         # print the folder
```

## The text

A placeholder (`[bonk]`) goes where the sound was made: a word the recogniser spelled as a sound is replaced by it, and a sound with no word goes after the word before it. It is put in after the gate, the speculative stitch and the smart join, on every path (rules only, the local model, a cloud provider, a hedge), by matching the heard words against the cleaned ones, so no model or rule can paraphrase, move or drop a placeholder. A long take that holds a sound is typed whole rather than sentence by sentence (a placeholder cannot go into a sentence already typed).

## Where the clips go

| Destination | What happens |
|---|---|
| T3 Code (`com.t3tools.t3code`) | The text is typed, then the clips are put on the clipboard as files alone (`text/uri-list`, no `text/plain`), pasted into the composer (it takes a paste of files with no text as attachments), and the clipboard gets the take's text back (or what was there, with `PP_KEEP_ON_CLIPBOARD=0`). Only while the take's own window still has focus. `PP_SOUND_CLIPS_AGENT=path` types paths instead. |
| A terminal (kitty, Ghostty, foot, …, or the `terminal` profile) | The clip's absolute path after each placeholder: `[bonk] /home/you/.local/share/shuush/clips/1797…/bonk.wav`. An agent in the terminal (Claude Code, Codex) can read it. |
| Anywhere else | The placeholders, and a notification: "3 sounds saved" with the folder. |

The pill shows each sound as a small waveform chip in the live words (in your desktop's dictation colours), a faint trailing chip while your voice goes on with no new word, and the clip's own shape once it is cut. Its ending counts them: "Typed · 3 sounds", "Typed · 2 sounds attached". With reduced motion the chips appear at once instead of fading in with their words.

## Privacy

Clips are cut only when the toggle knew the field to be safe (the take's `privacy` is `known:*`). Never for a private take, a password or other sensitive field, a take whose field is unknown or still pending, while kuwai says the screen is shared (its pill wish has `hide`, which it also sets when it cannot tell), or without the take's own audio. In each case the audio is dropped and the text is typed as usual. The attach step checks again before it touches the clipboard, and never runs when the clipboard holds a password manager's copy. Clips never leave your machine except as the attachment you dictated them into.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `PP_SOUND_CLIPS` | `0` | Turn sound clips on. |
| `PP_SOUND_CLIPS_MAX` | `6` | Most sounds in one take. |
| `PP_SOUND_CLIPS_MAX_MS` | `3000` | Longest clip. |
| `PP_SOUND_CLIPS_DAYS` | `7` | Keep clips this many days (`0`: no age limit). |
| `PP_SOUND_CLIPS_MAX_MB` | `200` | Keep all clips within this size (`0`: no size limit). |
| `PP_SOUND_CLIPS_AGENT` | `attach` | `path`: in T3 Code, type paths instead of attaching. |
| `PP_SOUND_CLIPS_DAEMON` | `1` | `0`: never ask the daemon for word times. |
| `PP_SOUND_CLIPS_WAIT_MS` | `1500` | How long the text waits for the detection after the cleanup is done; past it, no clips this take. |

## Limits

- Detection is a heuristic: a voiced sigh or a hum said with no word can be taken for a sound, a quiet hiss missed.
- The attach path into T3 Code is checked against T3 Code's source and with fakes, not yet on the live app: Electron must turn a pasted `text/uri-list` into files on Wayland.
- Only Hyprland can check that the take's window still has focus; elsewhere nothing is attached.
- The live chip while recording is a hint from the meter and the live words; the chips that stay come from the words and, after the take, from its audio.
