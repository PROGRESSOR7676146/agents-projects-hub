# Antigravity ACP dialogue prototype

This developer experiment runs a real Antigravity client against a scripted
Gemini endpoint. The original eight scenarios run without the Hub worker. All scenarios use fictional data and no live model or Telegram transport. [ADR 0142](../decisions/0142-antigravity-turns.md)
continues to govern worker execution and later input.

## Reproduce

From the repository root, use Linux with bubblewrap, unprivileged namespaces,
GNU timeout, Python 3.11+ at /usr/bin/python3 and a trusted standalone agy
executable. The tested wire format is specific to agy 1.6.2. Use the executable
itself, as a launcher may depend on files absent from the namespace.

```bash
python -m unittest tests.test_acp_lab
bash scripts/acp_lab/run.sh /home/example/bin/agy
```

Append scenario names to select or repeat cases. Each gets a fresh PID and
network namespace, empty home and workspace, read-only program files, cleared
environment and a 45-second external deadline. The only network interface is
loopback. The fixture accepts generation only at the exact selected model path.
It checks that a title request containing the initial prompt reached the local
guard and received a refusal. No upstream exists. Never point the fixture at a
real service. Missing isolation or unrecognized evidence must fail the run.

## What a pass demonstrates

| Scenario | Observable result |
| --- | --- |
| double | Two corrections occur once each in order at the model. One public step precedes a file read. Only the final answer closes the turn. |
| draft | The newer message replaces an earlier draft even without a tool boundary. |
| edit | The client in sandboxed accept-edits mode writes the expected disposable file. |
| choice, free | A single-choice form returns the selected label or custom text in the next model request. |
| cancel, stop | Cancellation at a form or after an early prompt result yields no final and no second main request. |
| disconnect | Killing the ACP front process after steering yields uncertainty. A new driver object cannot claim the same job again inside this fixture. |

The protocol object tracks outstanding JSON-RPC IDs, including out-of-order
results. Sending two corrections without waiting can reverse their order at
the model. The driver holds the first model response and submits each correction
only when one prompt remains outstanding. An early result alone proves neither
delivery to the model nor incorporation in the answer. The fixture checks the
model inputs separately. Unknown requests, including permission prompts, stop
the experiment. Only the first valid reply to the matching form is consumed.

## Prototype limits

The fixture owns a single disposable claim file. It does not establish durable
recovery across restarts, production route enforcement, process-scope cleanup
on a deployed worker or the semantics of other client versions.

## Hub worker exercise

Use a Linux checkout with the project virtual environment active, Git and
a standalone Python installation. Run the following command from the root.

```bash
bash scripts/acp_lab/run.sh /home/example/bin/agy worker worker-loss worker-tool worker-question worker-custom
```

These additional scenarios run the [queued implementation](../decisions/0145-antigravity-acp-queue.md).
They use the actual Controller, SQLite queue, external worker, ACP binary and HTTP
relay inside the same disposable namespaces. The sender uses a recording bot.
The scripted endpoint holds each of two responses while another Telegram
update enters the queue. Verify ordered model inputs, one delivered answer,
then a fresh worker resuming the same native history. A tool-first follow-up checks that the earlier public answer survives in the same delivery when the next question starts with a file read. The loss scenario cuts
the first stream after a correction is reserved. Verify one upstream request,
two uncertain jobs and an untouched queued tail. The fixture runs outside a
service manager and cannot prove deployed scope cleanup or live routing.

The two question exercises enable [ADR 0146](../decisions/0146-acp-native-questions.md)
for the fictional Hub bot. A recording sender captures the actual keyboard.
The Controller processes a numbered callback or the custom button and a
text Reply. The next model request must contain the expected tool response.
Each exercise requires the original job to complete with one final delivery.

## Reproduce the model checks

With the same prerequisites, run the worker across all 14 explicit pairs in
[ADR 0145](../decisions/0145-antigravity-acp-queue.md). Each run checks two
ordered corrections and native resume. The fictional catalog serves Flash
under its bare name and the other three families under level-specific IDs.
The endpoint checks the URL and thinking level independently on every call.
The original worker scenarios without a suffix exercise the no-catalog path.

```bash
bash scripts/acp_lab/run.sh /home/example/bin/agy matrix
bash scripts/acp_lab/run.sh /home/example/bin/agy \
  worker-question:gemini-4-neon:xhigh worker-custom:gemini-4-carbon:medium \
  worker-loss:gemini-4-hydrogen:low worker-tool:gemini-3.8-flash:high \
  stop:gemini-4-neon:low cancel:gemini-4-hydrogen:xhigh
```

The suffix selects a family and explicit level for that isolated scenario.
The last two scenarios exercise cancellation in the protocol driver. They
cannot establish managed worker scope cleanup. No scenario tests account
availability, live model quality, subscription billing or Telegram routing.
