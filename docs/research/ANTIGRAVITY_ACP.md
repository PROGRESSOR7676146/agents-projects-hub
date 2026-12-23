# Antigravity ACP dialogue prototype

This developer experiment runs a real Antigravity client against a scripted
Gemini endpoint. It has no Hub entry point, credentials, live model, Telegram
transport or installation step. [ADR 0142](../decisions/0142-antigravity-turns.md)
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

## Limits and next check

The fixture owns a single disposable claim file. It does not establish durable
recovery across restarts, production route enforcement, process-scope cleanup
on a deployed worker or the semantics of other client versions. The next
integration check needs an ordered pending-input queue, a fail-closed local
model route, a retained job claim, and verified worker cleanup. Keep unsent
input distinct from uncertain writes. Bind forms to the owning topic, session
and request before adding buttons. Live Gemini and Telegram acceptance remain
separate.
