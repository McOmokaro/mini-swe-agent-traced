# Security Policy

## The design boundary (read this first)

**mini-swe-agent executes shell commands authored by a language model — that is its purpose, not a defect.** Running this harness is equivalent to running arbitrary code from the model, in the environment you give it. Treat every task as untrusted input:

- Run it in a disposable sandbox (container, VM, or a dedicated user) — not on a machine with credentials you care about.
- Review the model's proposed commands when the stakes justify it (drop `--yolo` to confirm each step interactively).
- Never give the agent broad filesystem or network access unless the task requires it.

Static scanners will flag `shell=True` in the environment adapters (`src/minisweagent/environments/*`). That is the harness's contract (see above); it is **accepted by design** in upstream and in this fork, which does not modify those files.

## Supported versions

The fixes in this fork track upstream `mini-swe-agent` 3.1.x. Security fixes to the fork's own changes (`src/minisweagent/models/litellm_model.py`, tests) are applied on `main`.

## Reporting a vulnerability

Please open a private security advisory via GitHub ("Security" tab → "Report a vulnerability") on this repository, or on upstream ([SWE-agent/mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent)) if the issue is inherited. Include: affected file/version, reproduction, and impact. There is no bounty program; acknowledgement is best-effort.

## Scope notes for the challenge judges

This repository is an entry for the DEV.to Sentry Agent Tracing Challenge. The tracing rig (`tracing/`) sends spans to **your own** Sentry project via `SENTRY_DSN`; no telemetry is sent anywhere by default. The `runs/*.jsonl` files are local audit records from the author's own runs; they contain no secrets or personal data.
