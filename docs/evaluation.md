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

The default corpus is `tests/eval/accuracy-synthetic.jsonl`. Its 64 cases cover
names, jargon, case-sensitive identifiers, lists, self-corrections, quantities,
negations, and longer takes. `cases.example.jsonl` is the small smoke test.
Select a private local case file explicitly with `--cases`.

A case can also supply `spoken` for the independently transcribed audio
reference and `terms` for exact-case scoring. Set `delivery_success` only
from a delivery receipt. The offline harness leaves that metric unmeasured.
The summary reports raw WER (before cleanup), exact-case identifier recall,
final-word recall, quantity and negation flips, a meaning-preservation proxy,
and the share of cases unchanged apart from outer whitespace. The proxy
requires the same normalized words and quantities, and compares negation with
its nearby content word. It can mark equivalent rephrasings as failures.

## Running it

```sh
python3 tests/eval/shuush_eval.py run --label mine            # no model: what is typed when none answers
python3 tests/eval/shuush_eval.py run --live --label mine     # your providers, one call a case
python3 tests/eval/shuush_eval.py score tests/eval/results/mine-live.jsonl --fails
python3 tests/eval/shuush_eval.py score tests/eval/results/mine-live.jsonl --judge   # + a local Ollama grade, 1-5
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
`--max-calls` stops a run before the total passes it. The optional judge runs with `--judge` against a local Ollama model
(`PP_JUDGE_MODEL=qwen3:1.7b` by default). It accepts only a loopback
`PP_JUDGE_URL` ending in `/api/chat`. `--max-calls` bounds judgments in the
current scoring run. No live provider credentials are required for judging.

For the two Groq models, `tests/eval/groq_compare.py --key-file FILE` uses the
same pipeline on ten fixed synthetic cases. It caps the run at 20 direct
requests, disables provider fallback and retries, and reports p50/p90 plus
metrics on cases both models finished. Use a separate file containing one
API key. The comparison never opens the configured secrets file.
