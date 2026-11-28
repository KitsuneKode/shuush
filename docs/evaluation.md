# Evaluating formatting and context

`tests/eval/shuush_eval.py` scores what Shuush types for a set of dictations,
each with where it goes and what is around it. Every change to the cleanup
(the prompt, the formatter, the gate, the styles) reports before/after on it.

## The cases

One JSON object a line:

```json
{"id": "num-01", "cat": "numbers", "mode": "default",
 "app": {"class": "zen", "title": "Inbox - Gmail"},
 "ctx": {"screen": "...", "draft": "...", "before_caret": "...",
         "field": {"before": "Hi Sam,\n\n", "after": ""}},
 "raw": "it costs twenty five dollars a month",
 "expect": "It costs $25 a month.",
 "must": ["$25"], "must_not": ["twenty"], "src": "history"}
```

`mode` is the profile the toggle would record for that window (`default`,
`terminal`, `agent`, `chat`). A case passes when every `must` string is in
the output and no `must_not` string is (`re:` starts a regular expression);
`exact` and a word-level similarity to `expect` are reported beside it.

The real set is built from your own history and stays on your machine:
`tests/eval/cases.local.jsonl` (gitignored), or
`$XDG_STATE_HOME/shuush/eval/cases.jsonl`. Anything that looks private or
secret is left out of it. `tests/eval/cases.example.jsonl` is a small
synthetic set in the same format (the unit tests run it).

## Running it

```sh
python3 tests/eval/shuush_eval.py run --label mine            # no model: what is typed when none answers
python3 tests/eval/shuush_eval.py run --live --label mine     # your providers, one call a case
python3 tests/eval/shuush_eval.py score tests/eval/results/mine-live.jsonl --fails
python3 tests/eval/shuush_eval.py score tests/eval/results/mine-live.jsonl --judge   # + an LLM grade, 1-5
python3 tests/eval/shuush_eval.py compare tests/eval/results/before-live.jsonl tests/eval/results/mine-live.jsonl
python3 tests/eval/shuush_eval.py bench --repeat 3            # the pre-model path's p50/p90
```

Each case runs the real `libexec/voxtype-postprocess.sh` (or `--root DIR`'s)
in a sandbox: a fake take directory carries the window and the screen
context, the field text sits where the input method writes it, and
`wl-paste`, `hyprctl` and notifications are stubs. Nothing is typed, copied
or recorded. The vocabulary is `tests/eval/vocabulary.txt`, so a run does not
depend on what was learned since.

`--live` sends each case to the providers in your `postprocess.env`
(`secrets.env` for keys). Groq's free tier allows about 8,000 tokens a
minute per key and a request is ~2,500, so live runs are paced (`--sleep`,
22-25 s is safe) and a case that no provider answered can be run again with
`--retry` (which also resumes a run that was stopped: results are written after every case). Every call is appended to `tests/eval/results/calls.log`, and
`--max-calls` stops a run before the total passes it. The judge only runs
with `--judge`, through the keep-alive proxy, and counts against the same
budget.
